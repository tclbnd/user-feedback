// jsc test prelude: Node API shims backed by generated VFS. Pure ASCII source.
var WORK_ROOT = '/private/tmp/zq-single-pilot-7bluelyi/N145/work';
var VFY = WORK_ROOT + '/verify';
var DIST_DIR = VFY + '/fixtures/dist';
var BIGDIST_DIR = VFY + '/fixtures/big-dist';

function utf8Encode(str) {
  var out = [];
  for (var i = 0; i < str.length; i++) {
    var c = str.charCodeAt(i);
    if (c < 0x80) out.push(c);
    else if (c < 0x800) out.push(0xc0 | (c >> 6), 0x80 | (c & 63));
    else if (c >= 0xd800 && c <= 0xdbff) {
      var c2 = str.charCodeAt(++i);
      var cp = 0x10000 + ((c & 0x3ff) << 10) + (c2 & 0x3ff);
      out.push(0xf0 | (cp >> 18), 0x80 | ((cp >> 12) & 63), 0x80 | ((cp >> 6) & 63), 0x80 | (cp & 63));
    } else out.push(0xe0 | (c >> 12), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
  }
  return new Uint8Array(out);
}

function utf8Decode(bytes) {
  var s = '';
  var i = 0;
  while (i < bytes.length) {
    var b = bytes[i++];
    var cp;
    if (b < 0x80) cp = b;
    else if (b < 0xe0) cp = ((b & 31) << 6) | (bytes[i++] & 63);
    else if (b < 0xf0) cp = ((b & 15) << 12) | ((bytes[i++] & 63) << 6) | (bytes[i++] & 63);
    else cp = ((b & 7) << 18) | ((bytes[i++] & 63) << 12) | ((bytes[i++] & 63) << 6) | (bytes[i++] & 63);
    if (cp > 0xffff) {
      cp -= 0x10000;
      s += String.fromCharCode(0xd800 + (cp >> 10), 0xdc00 + (cp & 1023));
    } else s += String.fromCharCode(cp);
  }
  return s;
}

var B64ALPHA = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
function b64Encode(bytes) {
  var out = '';
  var i = 0;
  for (; i + 3 <= bytes.length; i += 3) {
    var n = (bytes[i] << 16) | (bytes[i + 1] << 8) | bytes[i + 2];
    out += B64ALPHA[(n >> 18) & 63] + B64ALPHA[(n >> 12) & 63] + B64ALPHA[(n >> 6) & 63] + B64ALPHA[n & 63];
  }
  var rem = bytes.length - i;
  if (rem === 1) {
    var n1 = bytes[i] << 16;
    out += B64ALPHA[(n1 >> 18) & 63] + B64ALPHA[(n1 >> 12) & 63] + '==';
  } else if (rem === 2) {
    var n2 = (bytes[i] << 16) | (bytes[i + 1] << 8);
    out += B64ALPHA[(n2 >> 18) & 63] + B64ALPHA[(n2 >> 12) & 63] + B64ALPHA[(n2 >> 6) & 63] + '=';
  }
  return out;
}
function b64Decode(str) {
  var clean = String(str).replace(/[^A-Za-z0-9+/=]/g, '');
  var vals = [];
  for (var i = 0; i < clean.length; i++) {
    var ch = clean[i];
    if (ch === '=') break;
    vals.push(B64ALPHA.indexOf(ch));
  }
  var out = [];
  for (var j = 0; j + 4 <= vals.length; j += 4) {
    var n = (vals[j] << 18) | (vals[j + 1] << 12) | (vals[j + 2] << 6) | vals[j + 3];
    out.push((n >> 16) & 255, (n >> 8) & 255, n & 255);
  }
  var rem = vals.length % 4;
  if (rem === 2) {
    var n = (vals[vals.length - 2] << 18) | (vals[vals.length - 1] << 12);
    out.push((n >> 16) & 255);
  } else if (rem === 3) {
    var n2 = (vals[vals.length - 3] << 18) | (vals[vals.length - 2] << 12) | (vals[vals.length - 1] << 6);
    out.push((n2 >> 16) & 255, (n2 >> 8) & 255);
  }
  return new Uint8Array(out);
}

function Buf(bytes) {
  var u = new Uint8Array(bytes);
  Object.setPrototypeOf(u, Buf.prototype);
  return u;
}
Buf.prototype = Object.create(Uint8Array.prototype);
Buf.prototype.constructor = Buf;
Buf.prototype.toString = function (enc) {
  if (enc === 'base64') return b64Encode(this);
  return utf8Decode(this);
};
var Buffer = {
  from: function (input, enc) {
    if (enc === 'base64') return Buf(b64Decode(String(input)));
    if (typeof input === 'string') return Buf(utf8Encode(input));
    return Buf(input);
  }
};

function posixNormalize(p) {
  p = String(p);
  var absolute = p.charAt(0) === '/';
  var parts = p.split('/');
  var out = [];
  for (var i = 0; i < parts.length; i++) {
    var part = parts[i];
    if (!part || part === '.') continue;
    if (part === '..') {
      if (out.length && out[out.length - 1] !== '..') out.pop();
      else if (!absolute) out.push('..');
    } else out.push(part);
  }
  return (absolute ? '/' : '') + out.join('/') || (absolute ? '/' : '.');
}
var __path = {
  sep: '/',
  join: function () { return posixNormalize([].slice.call(arguments).join('/')); },
  resolve: function () {
    var p = [].slice.call(arguments).join('/');
    if (p.charAt(0) !== '/') p = WORK_ROOT + '/' + p;
    return posixNormalize(p);
  },
  dirname: function (p) {
    var n = posixNormalize(p);
    var i = n.lastIndexOf('/');
    return i <= 0 ? '/' : n.slice(0, i);
  },
  relative: function (from, to) {
    from = posixNormalize(from); to = posixNormalize(to);
    if (from === to) return '';
    var f = from.split('/').filter(Boolean);
    var t = to.split('/').filter(Boolean);
    var i = 0;
    while (i < f.length && i < t.length && f[i] === t[i]) i++;
    var up = [];
    for (var k = i; k < f.length; k++) up.push('..');
    var down = t.slice(i);
    return up.concat(down).join('/');
  }
};
var join = __path.join, resolve = __path.resolve, relative = __path.relative, dirname = __path.dirname;

var VFS = JSON.parse(read(VFY + '/vfs.json'));
function readFileSyncShim(p, enc) {
  var key = String(p);
  if (Object.prototype.hasOwnProperty.call(VFS.files, key)) {
    if (enc === 'utf8' || enc === 'utf-8') return VFS.files[key];
    return Buf(utf8Encode(VFS.files[key]));
  }
  var text = read(key);
  if (enc === 'utf8' || enc === 'utf-8') return text;
  return Buf(utf8Encode(text));
}
function readdirSyncShim(dir, opts) {
  var list = VFS.dirs[String(dir)] || [];
  if (opts && opts.withFileTypes) {
    return list.map(function (e) {
      return { name: e.n, isDirectory: function () { return e.t === 'd'; }, isFile: function () { return e.t === 'f'; }, isSymbolicLink: function () { return false; } };
    });
  }
  return list.map(function (e) { return e.n; });
}
function statSyncShim(p) {
  return { isFile: function () { return true; }, isDirectory: function () { return false; } };
}
var readFileSync = readFileSyncShim;
var readdirSync = readdirSyncShim;
var statSync = statSyncShim;
var realpathSync = function (p) { return String(p); };
var pathToFileURL = function (p) { return { href: 'file://' + String(p) }; };

var __pass = 0, __fail = 0, __failures = [];
function deepEqual(a, b) {
  if (a === b) return true;
  if (typeof a !== typeof b) return false;
  if (Array.isArray(a) || Array.isArray(b)) {
    if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
    for (var i = 0; i < a.length; i++) if (!deepEqual(a[i], b[i])) return false;
    return true;
  }
  if (a && b && typeof a === 'object') {
    var ka = Object.keys(a), kb = Object.keys(b);
    if (ka.length !== kb.length) return false;
    for (var j = 0; j < ka.length; j++) {
      var k = ka[j];
      if (!Object.prototype.hasOwnProperty.call(b, k) || !deepEqual(a[k], b[k])) return false;
    }
    return true;
  }
  return false;
}
function check(name, cond) {
  if (cond) { __pass++; }
  else { __fail++; __failures.push(name); print('FAIL: ' + name); }
}
function eq(name, actual, expected) {
  if (deepEqual(actual, expected)) __pass++;
  else {
    __fail++; __failures.push(name);
    print('FAIL: ' + name);
    print('  expected: ' + JSON.stringify(expected));
    print('  actual:   ' + JSON.stringify(actual));
  }
}

;
// Pure-JS SHA-2 shim for jsc (Node uses node:crypto in the real module).
function rotr32(x, n) { return (x >>> n) | (x << (32 - n)); }

var K256 = [
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2];

function sha256Bytes(bytes) {
  var H = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
  var bitLen = bytes.length * 8;
  var total = ((bytes.length + 9 + 63) >> 6) << 6;
  var p = new Uint8Array(total);
  p.set(bytes);
  p[bytes.length] = 0x80;
  var dv = new DataView(p.buffer);
  dv.setUint32(total - 8, Math.floor(bitLen / 0x100000000));
  dv.setUint32(total - 4, bitLen >>> 0);
  var W = new Uint32Array(64);
  for (var off = 0; off < total; off += 64) {
    for (var i = 0; i < 16; i++) W[i] = dv.getUint32(off + i * 4);
    for (i = 16; i < 64; i++) {
      var x15 = W[i - 15], x2 = W[i - 2];
      var s0 = rotr32(x15, 7) ^ rotr32(x15, 18) ^ (x15 >>> 3);
      var s1 = rotr32(x2, 17) ^ rotr32(x2, 19) ^ (x2 >>> 10);
      W[i] = (W[i - 16] + s0 + W[i - 7] + s1) >>> 0;
    }
    var a = H[0], b = H[1], c = H[2], d = H[3], e = H[4], f = H[5], g = H[6], h = H[7];
    for (i = 0; i < 64; i++) {
      var S1 = rotr32(e, 6) ^ rotr32(e, 11) ^ rotr32(e, 25);
      var ch = (e & f) ^ (~e & g);
      var t1 = (h + S1 + ch + K256[i] + W[i]) >>> 0;
      var S0 = rotr32(a, 2) ^ rotr32(a, 13) ^ rotr32(a, 22);
      var maj = (a & b) ^ (a & c) ^ (b & c);
      var t2 = (S0 + maj) >>> 0;
      h = g; g = f; f = e; e = (d + t1) >>> 0;
      d = c; c = b; b = a; a = (t1 + t2) >>> 0;
    }
    H[0] = (H[0] + a) >>> 0; H[1] = (H[1] + b) >>> 0; H[2] = (H[2] + c) >>> 0; H[3] = (H[3] + d) >>> 0;
    H[4] = (H[4] + e) >>> 0; H[5] = (H[5] + f) >>> 0; H[6] = (H[6] + g) >>> 0; H[7] = (H[7] + h) >>> 0;
  }
  var out = new Uint8Array(32);
  var ov = new DataView(out.buffer);
  for (i = 0; i < 8; i++) ov.setUint32(i * 4, H[i]);
  return out;
}

var MASK64 = (1n << 64n) - 1n;
function rotr64(x, n) { return ((x >> BigInt(n)) | (x << BigInt(64 - n))) & MASK64; }

var K512 = [
  0x428a2f98d728ae22n, 0x7137449123ef65cdn, 0xb5c0fbcfec4d3b2fn, 0xe9b5dba58189dbbcn,
  0x3956c25bf348b538n, 0x59f111f1b605d019n, 0x923f82a4af194f9bn, 0xab1c5ed5da6d8118n,
  0xd807aa98a3030242n, 0x12835b0145706fben, 0x243185be4ee4b28cn, 0x550c7dc3d5ffb4e2n,
  0x72be5d74f27b896fn, 0x80deb1fe3b1696b1n, 0x9bdc06a725c71235n, 0xc19bf174cf692694n,
  0xe49b69c19ef14ad2n, 0xefbe4786384f25e3n, 0x0fc19dc68b8cd5b5n, 0x240ca1cc77ac9c65n,
  0x2de92c6f592b0275n, 0x4a7484aa6ea6e483n, 0x5cb0a9dcbd41fbd4n, 0x76f988da831153b5n,
  0x983e5152ee66dfabn, 0xa831c66d2db43210n, 0xb00327c898fb213fn, 0xbf597fc7beef0ee4n,
  0xc6e00bf33da88fc2n, 0xd5a79147930aa725n, 0x06ca6351e003826fn, 0x142929670a0e6e70n,
  0x27b70a8546d22ffcn, 0x2e1b21385c26c926n, 0x4d2c6dfc5ac42aedn, 0x53380d139d95b3dfn,
  0x650a73548baf63den, 0x766a0abb3c77b2a8n, 0x81c2c92e47edaee6n, 0x92722c851482353bn,
  0xa2bfe8a14cf10364n, 0xa81a664bbc423001n, 0xc24b8b70d0f89791n, 0xc76c51a30654be30n,
  0xd192e819d6ef5218n, 0xd69906245565a910n, 0xf40e35855771202an, 0x106aa07032bbd1b8n,
  0x19a4c116b8d2d0c8n, 0x1e376c085141ab53n, 0x2748774cdf8eeb99n, 0x34b0bcb5e19b48a8n,
  0x391c0cb3c5c95a63n, 0x4ed8aa4ae3418acbn, 0x5b9cca4f7763e373n, 0x682e6ff3d6b2b8a3n,
  0x748f82ee5defb2fcn, 0x78a5636f43172f60n, 0x84c87814a1f0ab72n, 0x8cc702081a6439ecn,
  0x90befffa23631e28n, 0xa4506cebde82bde9n, 0xbef9a3f7b2c67915n, 0xc67178f2e372532bn,
  0xca273eceea26619cn, 0xd186b8c721c0c207n, 0xeada7dd6cde0eb1en, 0xf57d4f7fee6ed178n,
  0x06f067aa72176fban, 0x0a637dc5a2c898a6n, 0x113f9804bef90daen, 0x1b710b35131c471bn,
  0x28db77f523047d84n, 0x32caab7b40c72493n, 0x3c9ebe0a15c9bebcn, 0x431d67c49c100d4cn,
  0x4cc5d4becb3e42b6n, 0x597f299cfc657e2an, 0x5fcb6fab3ad6faecn, 0x6c44198c4a475817n];

var H512_INIT = [
  0x6a09e667f3bcc908n, 0xbb67ae8584caa73bn, 0x3c6ef372fe94f82bn, 0xa54ff53a5f1d36f1n,
  0x510e527fade682d1n, 0x9b05688c2b3e6c1fn, 0x1f83d9abfb41bd6bn, 0x5be0cd19137e2179n];
var H384_INIT = [
  0xcbbb9d5dc1059ed8n, 0x629a292a367cd507n, 0x9159015a3070dd17n, 0x152fecd8f70e5939n,
  0x67332667ffc00b31n, 0x8eb44a8768581511n, 0xdb0c2e0d64f98fa7n, 0x47b5481dbefa4fa4n];

function sha512Family(bytes, Hinit, outLen) {
  var bitLen = BigInt(bytes.length) * 8n;
  var total = ((bytes.length + 1 + 16 + 127) >> 7) << 7;
  var p = new Uint8Array(total);
  p.set(bytes);
  p[bytes.length] = 0x80;
  var dv = new DataView(p.buffer);
  dv.setBigUint64(total - 16, 0n, false);
  dv.setBigUint64(total - 8, bitLen, false);
  var H = Hinit.slice();
  var W = new Array(80);
  for (var off = 0; off < total; off += 128) {
    for (var i = 0; i < 16; i++) W[i] = dv.getBigUint64(off + i * 8, false);
    for (i = 16; i < 80; i++) {
      var x15 = W[i - 15], x2 = W[i - 2];
      var s0 = rotr64(x15, 1) ^ rotr64(x15, 8) ^ (x15 >> 7n);
      var s1 = rotr64(x2, 19) ^ rotr64(x2, 61) ^ (x2 >> 6n);
      W[i] = (W[i - 16] + s0 + W[i - 7] + s1) & MASK64;
    }
    var a = H[0], b = H[1], c = H[2], d = H[3], e = H[4], f = H[5], g = H[6], h = H[7];
    for (i = 0; i < 80; i++) {
      var S1 = rotr64(e, 14) ^ rotr64(e, 18) ^ rotr64(e, 41);
      var ch = (e & f) ^ ((~e) & MASK64 & g);
      var t1 = (h + S1 + ch + K512[i] + W[i]) & MASK64;
      var S0 = rotr64(a, 28) ^ rotr64(a, 34) ^ rotr64(a, 39);
      var maj = (a & b) ^ (a & c) ^ (b & c);
      var t2 = (S0 + maj) & MASK64;
      h = g; g = f; f = e; e = (d + t1) & MASK64;
      d = c; c = b; b = a; a = (t1 + t2) & MASK64;
    }
    H[0] = (H[0] + a) & MASK64; H[1] = (H[1] + b) & MASK64; H[2] = (H[2] + c) & MASK64; H[3] = (H[3] + d) & MASK64;
    H[4] = (H[4] + e) & MASK64; H[5] = (H[5] + f) & MASK64; H[6] = (H[6] + g) & MASK64; H[7] = (H[7] + h) & MASK64;
  }
  var out = new Uint8Array(outLen);
  var ov = new DataView(out.buffer);
  for (i = 0; i < outLen / 8; i++) ov.setBigUint64(i * 8, H[i], false);
  return out;
}

var createHash = function (alg) {
  var chunks = [];
  return {
    update: function (buf) {
      if (buf && buf.length !== undefined) chunks.push(buf instanceof Uint8Array ? buf : utf8Encode(String(buf)));
      else chunks.push(utf8Encode(String(buf)));
      return this;
    },
    digest: function (enc) {
      var total = 0;
      for (var i = 0; i < chunks.length; i++) total += chunks[i].length;
      var all = new Uint8Array(total);
      var o = 0;
      for (i = 0; i < chunks.length; i++) { all.set(chunks[i], o); o += chunks[i].length; }
      var bytes;
      if (alg === 'sha256') bytes = sha256Bytes(all);
      else if (alg === 'sha384') bytes = sha512Family(all, H384_INIT, 48);
      else if (alg === 'sha512') bytes = sha512Family(all, H512_INIT, 64);
      else throw new Error('unsupported hash ' + alg);
      if (enc === 'base64') return b64Encode(bytes);
      var hex = '';
      for (i = 0; i < bytes.length; i++) hex += ('0' + bytes[i].toString(16)).slice(-2);
      return hex;
    }
  };
};

;

const CURRENCIES = new Set(['CNY', 'USD', 'EUR', 'GBP', 'JPY', 'HKD', 'SGD']);
const SIGN_ALGS = new Set(['ed25519', 'es256', 'sm2-sm3']);
const DANGEROUS_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const SRI_LENGTHS = { sha256: 32, sha384: 48, sha512: 64 };

const cmpCode = (a, b) => (a < b ? -1 : a > b ? 1 : 0);

function compareCycleArrays(a, b) {
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i++) {
    const c = cmpCode(a[i], b[i]);
    if (c) return c;
  }
  return a.length - b.length;
}

/* ---------------- endpoint validation ---------------- */

function hasBadUrlChar(s) {
  for (const ch of String(s)) {
    const c = ch.codePointAt(0);
    if (c <= 0x20 || (c >= 0x7f && c <= 0x9f) || c === 0xa0 || c === 0x1680 || c === 0x180e ||
        c === 0x2028 || c === 0x2029 || c === 0x202f || c === 0x205f || c === 0x3000 || c === 0xfeff ||
        (c >= 0x2000 && c <= 0x200a) || (c >= 0x200b && c <= 0x200f) || (c >= 0x2060 && c <= 0x2064)) return true;
  }
  return false;
}

function percentDecodeFixed(s) {
  let cur = String(s);
  for (let round = 0; round < 8; round++) {
    const next = cur.replace(/%([0-9a-fA-F]{2})/g, (_, h) => String.fromCharCode(parseInt(h, 16)));
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

function parseNumTokenBig(tok) {
  if (/^0x[0-9a-fA-F]+$/.test(tok)) return BigInt('0x' + tok.slice(2));
  if (/^0[0-7]+$/.test(tok) && tok.length > 1) return BigInt('0o' + tok.slice(1));
  if (/^\d+$/.test(tok)) return BigInt(tok);
  return null;
}

function parseIPv4Literal(host) {
  const parts = host.split('.');
  if (parts.length === 1) {
    const n = parseNumTokenBig(parts[0]);
    if (n === null || n < 0n || n > 0xFFFFFFFFn) return null;
    return [(n >> 24n) & 255n, (n >> 16n) & 255n, (n >> 8n) & 255n, n & 255n].map(Number).join('.');
  }
  if (parts.length > 4) return null;
  const octets = [];
  for (let i = 0; i < parts.length; i++) {
    const isLast = i === parts.length - 1;
    const v = parseNumTokenBig(parts[i]);
    if (v === null || v < 0n) return null;
    if (parts.length === 4) {
      if (v > 255n) return null;
      octets.push(Number(v));
    } else if (!isLast) {
      if (v > 255n) return null;
      octets.push(Number(v));
    } else {
      const bytes = (4 - parts.length + 1) * 8;
      const max = (1n << BigInt(bytes)) - 1n;
      if (v > max) return null;
      for (let k = 0; k < bytes / 8; k++) octets.push(Number((v >> BigInt(bytes - 8 * (k + 1))) & 255n));
    }
  }
  return octets.length === 4 ? octets.join('.') : null;
}

const IPV4_BLOCKS = [
  [0, 0, 0, 0, 8], [10, 0, 0, 0, 8], [100, 64, 0, 0, 10], [127, 0, 0, 0, 8],
  [169, 254, 0, 0, 16], [172, 16, 0, 0, 12], [192, 0, 0, 0, 24], [192, 0, 2, 0, 24],
  [192, 88, 99, 0, 24], [192, 168, 0, 0, 16], [198, 18, 0, 0, 15], [198, 51, 100, 0, 24],
  [203, 0, 113, 0, 24], [224, 0, 0, 0, 4], [240, 0, 0, 0, 4],
];

function isBlockedIPv4(o) {
  const num = ((o[0] << 24) >>> 0) + (o[1] << 16) + (o[2] << 8) + o[3];
  for (const [b0, b1, b2, b3, bits] of IPV4_BLOCKS) {
    const base = ((b0 << 24) >>> 0) + (b1 << 16) + (b2 << 8) + b3;
    const mask = bits === 0 ? 0 : (0xFFFFFFFF << (32 - bits)) >>> 0;
    if ((num & mask) === (base & mask)) return true;
  }
  return false;
}

function parseIPv6Literal(input) {
  let s = input.toLowerCase();
  const pct = s.indexOf('%');
  if (pct !== -1) s = s.slice(0, pct);
  const v4m = s.match(/(?:^|:)((?:\d{1,3}\.){3}\d{1,3})$/);
  if (v4m) {
    const v4 = parseIPv4Literal(v4m[1]);
    if (!v4) return null;
    const o = v4.split('.').map(Number);
    s = s.slice(0, s.length - v4m[1].length) + ((o[0] << 8) | o[1]).toString(16) + ':' + ((o[2] << 8) | o[3]).toString(16);
  }
  let groups;
  const dc = s.indexOf('::');
  if (dc !== -1) {
    const left = s.slice(0, dc).split(':').filter(Boolean);
    const right = s.slice(dc + 2).split(':').filter(Boolean);
    const missing = 8 - left.length - right.length;
    if (missing < 0) return null;
    groups = [...left, ...new Array(missing).fill('0'), ...right];
  } else {
    groups = s.split(':');
  }
  if (groups.length !== 8) return null;
  const bytes = [];
  for (const g of groups) {
    if (!/^[0-9a-f]{1,4}$/.test(g)) return null;
    const v = parseInt(g, 16);
    bytes.push((v >> 8) & 255, v & 255);
  }
  return bytes;
}

function isBlockedIPv6(b) {
  if (b.every(x => x === 0)) return true; // ::
  if (b[15] === 1 && b.slice(0, 15).every(x => x === 0)) return true; // ::1
  if (b.slice(0, 10).every(x => x === 0) && b[10] === 0xff && b[11] === 0xff) return true; // ::ffff:
  if ((b[0] & 0xfe) === 0xfc) return true; // ULA fc00::/7
  if (b[0] === 0xfe && (b[1] & 0xc0) === 0x80) return true; // link-local
  if (b[0] === 0xff) return true; // multicast
  const w0 = (b[0] << 8) | b[1];
  const w1 = (b[2] << 8) | b[3];
  if (w0 === 0x2001 && w1 === 0x0000) return true; // Teredo
  if (w0 === 0x2001 && w1 === 0x0db8) return true; // documentation
  if (w0 === 0x2002) return true; // 6to4
  if (w0 === 0x0064 && w1 === 0xff9b) return true; // NAT64
  return (b[0] & 0xe0) !== 0x20; // only 2000::/3 global unicast
}

const LOCAL_DOMAIN_SUFFIXES = ['.localhost', '.local', '.localdomain', '.internal', '.lan', '.home', '.test', '.example', '.invalid', '.corp'];

function isPublicHost(host) {
  if (!host) return false;
  const h = host.toLowerCase();
  if (h.includes(':')) {
    const v6 = parseIPv6Literal(h);
    return !!v6 && !isBlockedIPv6(v6);
  }
  const v4 = parseIPv4Literal(h);
  if (v4) return !isBlockedIPv4(v4.split('.').map(Number));
  if (h === 'localhost' || h === 'ip6-localhost' || h === 'ip6-loopback') return false;
  for (const suf of LOCAL_DOMAIN_SUFFIXES) if (h.endsWith(suf)) return false;
  if (!h.includes('.')) return false;
  if (!/^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$/.test(h)) return false;
  if (/^\d+$/.test(h.slice(h.lastIndexOf('.') + 1))) return false;
  return true;
}

function pathPartOf(url) {
  const m = /^([^?#]*)([?#][\s\S]*)?$/.exec(url);
  return m ? m[1] : url;
}

function hasTraversal(decodedPath) {
  for (const seg of decodedPath.split('/')) if (seg === '.' || seg === '..') return true;
  return false;
}

function validateRelativePath(raw, decoded) {
  const rawPath = pathPartOf(raw);
  const decPath = pathPartOf(decoded);
  if (rawPath.includes('//') || decPath.includes('//')) return false;
  return !hasTraversal(decPath);
}

function parseHttpsAuthority(raw) {
  const m = /^https:\/\//i.exec(raw);
  if (!m) return null;
  const rest = raw.slice(m[0].length);
  const cut = rest.search(/[\/?#]/);
  const auth = cut === -1 ? rest : rest.slice(0, cut);
  const tail = cut === -1 ? '' : rest.slice(cut);
  if (auth.lastIndexOf('@') !== -1) return { credential: true };
  let hostPort = auth;
  let host;
  let port = null;
  if (hostPort.startsWith('[')) {
    const close = hostPort.indexOf(']');
    if (close === -1) return null;
    host = hostPort.slice(1, close);
    const after = hostPort.slice(close + 1);
    if (after) {
      if (!/^:\d+$/.test(after)) return null;
      port = Number(after.slice(1));
    }
  } else {
    const colon = hostPort.lastIndexOf(':');
    if (colon !== -1) {
      const maybePort = hostPort.slice(colon + 1);
      if (!/^\d+$/.test(maybePort)) return null;
      host = hostPort.slice(0, colon);
      port = Number(maybePort);
    } else {
      host = hostPort;
    }
  }
  if (!host) return null;
  if (port !== null && (!Number.isInteger(port) || port < 1 || port > 65535)) return null;
  return { host, tail };
}

function validateHttpsAbsolute(raw) {
  const parsed = parseHttpsAuthority(raw);
  if (!parsed || parsed.credential) return false;
  if (!isPublicHost(parsed.host)) return false;
  const rawPath = pathPartOf(parsed.tail);
  const decPath = pathPartOf(percentDecodeFixed(parsed.tail));
  if (rawPath.includes('//') || decPath.includes('//')) return false;
  return !hasTraversal(decPath);
}

/**
 * policy: 'public-https' (erpCallbackUrl) | 'site-or-https' (voucherViewUrl / attachmentUrl)
 */
function validateEndpoint(raw, policy) {
  if (typeof raw !== 'string' || raw.length === 0) return false;
  if (raw.includes('\\') || hasBadUrlChar(raw)) return false;
  const decoded = percentDecodeFixed(raw);
  if (decoded.includes('\\') || hasBadUrlChar(decoded)) return false;
  if (policy === 'public-https') return validateHttpsAbsolute(raw);
  if (raw.startsWith('/')) {
    if (raw.startsWith('//')) return false;
    return validateRelativePath(raw, decoded);
  }
  if (/^https:\/\//i.test(raw)) return validateHttpsAbsolute(raw);
  return false;
}

/* ---------------- rich HTML sanitization ---------------- */

const HTML_NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', copy: '©', reg: '®',
  trade: '™', hellip: '…', mdash: '—', ndash: '–', lsquo: '‘', rsquo: '’', ldquo: '“',
  rdquo: '”', laquo: '«', raquo: '»', times: '×', divide: '÷', deg: '°', para: '¶',
  middot: '·', bull: '•', cent: '¢', pound: '£', yen: '¥', euro: '€', sect: '§',
  micro: 'µ', dagger: '†', Dagger: '‡', permil: '‰', sup1: '¹', sup2: '²', sup3: '³',
  frac12: '½', frac14: '¼', frac34: '¾', alpha: 'α', beta: 'β', gamma: 'γ', delta: 'δ',
  epsilon: 'ε', theta: 'θ', lambda: 'λ', mu: 'μ', pi: 'π', sigma: 'σ', phi: 'φ',
  omega: 'ω', Delta: 'Δ', Theta: 'Θ', Lambda: 'Λ', Pi: 'Π', Sigma: 'Σ', Phi: 'Φ',
  Omega: 'Ω', nbsp: ' ', thinsp: ' ', ensp: ' ', emsp: ' ',
};

function decodeHtmlEntitiesFixed(input) {
  let cur = String(input);
  if (!cur.includes('&')) return cur;
  for (let round = 0; round < 10; round++) {
    const next = cur.replace(/&(#x[0-9a-fA-F]+|#\d+|[a-zA-Z][a-zA-Z0-9]{0,31});?/g, (match, body) => {
      if (body[0] === '#') {
        try {
          const cp = body[1] === 'x' || body[1] === 'X' ? parseInt(body.slice(2), 16) : parseInt(body.slice(1), 10);
          if (Number.isInteger(cp) && cp >= 0 && cp <= 0x10FFFF) return String.fromCodePoint(cp);
        } catch { /* fall through */ }
        return match;
      }
      return Object.prototype.hasOwnProperty.call(HTML_NAMED_ENTITIES, body) ? HTML_NAMED_ENTITIES[body] : match;
    });
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

const HTML_ALLOWED_TAGS = new Set([
  'p', 'br', 'b', 'strong', 'i', 'em', 'u', 's', 'del', 'ins', 'mark', 'small', 'sub', 'sup',
  'span', 'div', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li', 'blockquote', 'pre',
  'code', 'hr', 'a', 'img', 'table', 'thead', 'tbody', 'tfoot', 'tr', 'td', 'th', 'caption',
  'colgroup', 'col', 'figure', 'figcaption', 'abbr', 'cite', 'q', 'time', 'kbd', 'samp',
  'var', 'details', 'summary',
]);

const HTML_DANGER_SUBTREE_TAGS = [
  'script', 'style', 'iframe', 'object', 'embed', 'applet', 'svg', 'math', 'template',
  'noscript', 'noembed', 'noframes', 'frame', 'frameset', 'title', 'head', 'xml',
];

const DANGER_TAG_RULES = HTML_DANGER_SUBTREE_TAGS.map(tag => ({
  present: new RegExp('<' + tag + '\\b', 'i'),
  complete: new RegExp('<' + tag + '\\b[^>]*>[\\s\\S]*?<\\/' + tag + '\\s*>', 'gi'),
  openEof: new RegExp('<' + tag + '\\b[^>]*>[\\s\\S]*$', 'gi'),
  close: new RegExp('<\\/' + tag + '\\s*>', 'gi'),
}));

function stripDangerSubtrees(s) {
  let out = s;
  for (const rule of DANGER_TAG_RULES) {
    if (!rule.present.test(out)) continue;
    out = out.replace(rule.complete, '');
    out = out.replace(rule.openEof, '');
    out = out.replace(rule.close, '');
  }
  return out;
}

function stripHtmlStructuralNoise(s) {
  let out = s;
  if (out.indexOf('<!--') !== -1) {
    out = out.replace(/<!--[\s\S]*?-->/g, '').replace(/<!--[\s\S]*$/g, '');
  }
  if (out.indexOf('<![CDATA[') !== -1) {
    out = out.replace(/<!\[CDATA\[[\s\S]*?\]\]>/gi, '').replace(/<!\[CDATA\[[\s\S]*$/gi, '');
  }
  if (out.indexOf('<?') !== -1) out = out.replace(/<\?[\s\S]*?\?>/g, '');
  if (out.indexOf('<!') !== -1) {
    out = out.replace(/<!\s*[^>]*>/g, '').replace(/<![\s\S]*$/g, '');
  }
  return out;
}

function tokenizeHtml(s) {
  const tokens = [];
  let i = 0;
  while (i < s.length) {
    const lt = s.indexOf('<', i);
    if (lt === -1) { tokens.push({ type: 'text', value: s.slice(i) }); break; }
    if (lt > i) tokens.push({ type: 'text', value: s.slice(i, lt) });
    let j = lt + 1;
    let quote = null;
    while (j < s.length) {
      const c = s[j];
      if (quote) { if (c === quote) quote = null; }
      else if (c === '"' || c === "'") quote = c;
      else if (c === '>') break;
      j++;
    }
    if (j >= s.length) { tokens.push({ type: 'text', value: s.slice(lt) }); break; }
    tokens.push({ type: 'tag', raw: s.slice(lt, j + 1) });
    i = j + 1;
  }
  return tokens;
}

function parseHtmlTag(raw) {
  const inner = raw.slice(1, -1);
  let p = 0;
  let closing = false;
  if (inner[p] === '/') { closing = true; p++; }
  const nameStart = p;
  while (p < inner.length && /[a-zA-Z0-9-]/.test(inner[p])) p++;
  const name = inner.slice(nameStart, p);
  let selfClosing = false;
  let end = inner.length;
  if (inner[end - 1] === '/') { selfClosing = true; end--; }
  const attrs = [];
  while (p < end) {
    while (p < end && /\s/.test(inner[p])) p++;
    if (p >= end) break;
    const anStart = p;
    while (p < end && !/[\s=]/.test(inner[p])) p++;
    const an = inner.slice(anStart, p);
    let av = '';
    while (p < end && /\s/.test(inner[p])) p++;
    if (inner[p] === '=') {
      p++;
      while (p < end && /\s/.test(inner[p])) p++;
      if (inner[p] === '"' || inner[p] === "'") {
        const q = inner[p++];
        const vs = p;
        while (p < end && inner[p] !== q) p++;
        av = inner.slice(vs, p);
        if (inner[p] === q) p++;
      } else {
        const vs = p;
        while (p < end && !/\s/.test(inner[p])) p++;
        av = inner.slice(vs, p);
      }
    }
    if (an) attrs.push({ name: an, value: av });
  }
  return { name, closing, selfClosing, attrs };
}

function escapeHtmlText(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function escapeHtmlAttr(s) {
  return s.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

const DROP_ATTR_NAMES = new Set(['style', 'formaction', 'action', 'background', 'poster', 'cite', 'longdesc', 'srcdoc', 'xmlns', 'xlink:href']);

function safeAnchorHref(href) {
  const h = href.trim();
  if (/^#[\w.-]+$/.test(h)) return h;
  return validateEndpoint(h, 'site-or-https') ? h : null;
}

function sanitizeRichHtml(input) {
  if (typeof input !== 'string') return input;
  let s = decodeHtmlEntitiesFixed(input);
  s = stripHtmlStructuralNoise(s);
  s = stripDangerSubtrees(s);
  const tokens = tokenizeHtml(s);
  const out = [];
  for (const tok of tokens) {
    if (tok.type === 'text') { out.push(escapeHtmlText(tok.value)); continue; }
    const tag = parseHtmlTag(tok.raw);
    if (!tag.name || !/^[a-zA-Z][a-zA-Z0-9-]*$/.test(tag.name)) { out.push(escapeHtmlText(tok.raw)); continue; }
    const name = tag.name.toLowerCase();
    if (tag.closing) {
      if (HTML_ALLOWED_TAGS.has(name)) out.push('</' + name + '>');
      continue;
    }
    if (!HTML_ALLOWED_TAGS.has(name)) continue; // unwrap disallowed tags, keep inner text
    const kept = [];
    let srcValue = null;
    for (const attr of tag.attrs) {
      const an = attr.name.toLowerCase();
      if (an.startsWith('on')) continue; // event handlers
      if (DROP_ATTR_NAMES.has(an)) continue;
      if (an === 'href') {
        if (name !== 'a') continue;
        const safe = safeAnchorHref(attr.value);
        if (safe === null) continue;
        kept.push({ name: 'href', value: safe });
        continue;
      }
      if (an === 'src') {
        if (name !== 'img') continue;
        if (!validateEndpoint(attr.value.trim(), 'site-or-https')) { srcValue = false; break; }
        srcValue = attr.value.trim();
        kept.push({ name: 'src', value: srcValue });
        continue;
      }
      if (an.startsWith('src') || an === 'href' || an === 'formaction') continue;
      kept.push({ name: an, value: attr.value });
    }
    if (name === 'img' && srcValue === false) continue; // img without valid source: drop element
    let markup = '<' + name;
    for (const a of kept) markup += ' ' + a.name + '="' + escapeHtmlAttr(a.value) + '"';
    markup += '>';
    out.push(markup);
  }
  return out.join('');
}

/* ---------------- report CSS cleaning ---------------- */

const SAFE_CSS_PROPS = new Set([
  'color', 'background-color', 'background', 'background-image', 'background-position',
  'background-repeat', 'background-size', 'background-attachment', 'background-clip', 'background-origin',
  'font', 'font-family', 'font-size', 'font-style', 'font-variant', 'font-weight', 'font-stretch',
  'line-height', 'text-align', 'text-align-last', 'text-decoration', 'text-decoration-line',
  'text-decoration-color', 'text-decoration-style', 'text-decoration-thickness', 'text-indent',
  'text-transform', 'text-overflow', 'white-space', 'word-spacing', 'letter-spacing', 'word-break',
  'word-wrap', 'overflow-wrap', 'hyphens', 'vertical-align',
  'margin', 'margin-top', 'margin-right', 'margin-bottom', 'margin-left',
  'padding', 'padding-top', 'padding-right', 'padding-bottom', 'padding-left',
  'border', 'border-top', 'border-right', 'border-bottom', 'border-left',
  'border-width', 'border-style', 'border-color', 'border-top-width', 'border-right-width',
  'border-bottom-width', 'border-left-width', 'border-top-style', 'border-right-style',
  'border-bottom-style', 'border-left-style', 'border-top-color', 'border-right-color',
  'border-bottom-color', 'border-left-color', 'border-radius', 'border-top-left-radius',
  'border-top-right-radius', 'border-bottom-right-radius', 'border-bottom-left-radius',
  'border-collapse', 'border-spacing',
  'width', 'min-width', 'max-width', 'height', 'min-height', 'max-height',
  'display', 'visibility', 'opacity', 'overflow', 'overflow-x', 'overflow-y',
  'float', 'clear', 'position', 'top', 'right', 'bottom', 'left', 'z-index',
  'box-shadow', 'text-shadow', 'list-style', 'list-style-type', 'list-style-position',
  'table-layout', 'caption-side', 'empty-cells',
  'flex', 'flex-direction', 'flex-wrap', 'flex-flow', 'flex-grow', 'flex-shrink', 'flex-basis',
  'justify-content', 'align-items', 'align-self', 'align-content', 'order', 'gap', 'row-gap', 'column-gap',
  'grid', 'grid-template', 'grid-template-columns', 'grid-template-rows', 'grid-column', 'grid-row',
  'object-fit', 'object-position', 'outline', 'outline-color', 'outline-style', 'outline-width',
  'cursor', 'pointer-events', 'user-select', 'resize', 'box-sizing', 'appearance', 'direction',
  'unicode-bidi', 'content', 'quotes', 'counter-reset', 'counter-increment',
]);

const DANGEROUS_CSS_PROPS = new Set(['behavior', '-moz-binding', 'binding', 'filter']);
const CSS_DANGER_RE = /@import|expression\s*\(|url\s*\(|image-set\s*\(|javascript\s*:|vbscript\s*:|data\s*:|<\/?[a-z!]/i;

function stripCssComments(s) {
  return s.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\*[\s\S]*$/g, '');
}

function unescapeCss(s) {
  return s.replace(/\\([0-9a-fA-F]{1,6})(?:[ \t\r\n\f]|(?![0-9a-fA-F]))?/g, (_, hex) => {
    try { return String.fromCodePoint(parseInt(hex, 16)); } catch { return ''; }
  }).replace(/\\(.)/g, '$1');
}

function splitCssChunks(s) {
  const chunks = [];
  let depthParen = 0;
  let quote = null;
  let start = 0;
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (quote) { if (c === quote) quote = null; continue; }
    if (c === '"' || c === "'") { quote = c; continue; }
    if (c === '(') depthParen++;
    else if (c === ')') depthParen = Math.max(0, depthParen - 1);
    else if ((c === ';' || c === '{' || c === '}') && depthParen === 0) {
      chunks.push(s.slice(start, i));
      start = i + 1;
    }
  }
  chunks.push(s.slice(start));
  return chunks;
}

function cleanReportCss(input) {
  if (typeof input !== 'string') return input;
  const s = unescapeCss(stripCssComments(input));
  const kept = [];
  for (const rawChunk of splitCssChunks(s)) {
    const chunk = rawChunk.trim();
    if (!chunk) continue;
    const m = /^(-?[a-zA-Z][\w-]*)\s*:\s*([\s\S]*)$/.exec(chunk);
    if (!m) continue; // at-rules, selectors and noise
    const prop = m[1].toLowerCase();
    const value = m[2].trim();
    if (DANGEROUS_CSS_PROPS.has(prop)) continue;
    if (!SAFE_CSS_PROPS.has(prop)) continue;
    if (CSS_DANGER_RE.test(chunk)) continue;
    kept.push(chunk);
  }
  return kept.join('; ');
}

/* ---------------- approval policy cleaning ---------------- */

const URL_FIELD_POLICY = {
  erpCallbackUrl: 'public-https',
  voucherViewUrl: 'site-or-https',
  attachmentUrl: 'site-or-https',
};

const ABSENT = Symbol('absent');

function cleanErpHeaders(val, rem) {
  if (!val || typeof val !== 'object' || Array.isArray(val)) return cleanConfigValue(val, rem);
  const groups = new Map();
  for (const [key, v] of Object.entries(val)) {
    if (DANGEROUS_KEYS.has(key)) { rem.keys++; continue; }
    if (typeof v !== 'string' || /[\r\n\0]/.test(key) || /[\r\n\0]/.test(v)) { rem.headers++; continue; }
    const low = key.toLowerCase();
    let group = groups.get(low);
    if (!group) { group = []; groups.set(low, group); }
    group.push({ key, value: v });
  }
  const out = {};
  for (const group of groups.values()) {
    if (group.length > 1) { rem.headers += group.length; continue; }
    out[group[0].key] = group[0].value;
  }
  return out;
}

function cleanConfigValue(v, rem, keyName) {
  if (Array.isArray(v)) return v.map(item => cleanConfigValue(item, rem));
  if (v && typeof v === 'object') {
    const out = {};
    for (const [k, val] of Object.entries(v)) {
      if (DANGEROUS_KEYS.has(k)) { rem.keys++; continue; }
      const cleaned = cleanConfigField(k, val, rem);
      if (cleaned !== ABSENT) out[k] = cleaned;
    }
    return out;
  }
  return v;
}

function cleanConfigField(k, val, rem) {
  const urlPolicy = URL_FIELD_POLICY[k];
  if (urlPolicy) {
    if (typeof val === 'string' && validateEndpoint(val, urlPolicy)) return val;
    rem.urls++;
    return ABSENT;
  }
  if (k === 'allowedCurrencies') {
    if (!Array.isArray(val)) return cleanConfigValue(val, rem);
    const seen = new Set();
    const out = [];
    for (const item of val) {
      const code = typeof item === 'string' ? item.replace(/\s+/g, '').toUpperCase() : '';
      if (!CURRENCIES.has(code)) { rem.currencies++; continue; }
      if (!seen.has(code)) { seen.add(code); out.push(code); }
    }
    return out;
  }
  if (k === 'signAlg') {
    if (typeof val !== 'string') { rem.policies++; return ABSENT; }
    const alg = val.replace(/\s+/g, '').toLowerCase();
    if (SIGN_ALGS.has(alg)) return alg;
    rem.policies++;
    return ABSENT;
  }
  if (k === 'erpHeaders') return cleanErpHeaders(val, rem);
  if (k === 'memoHtml' || k === 'footnoteHtml') {
    return typeof val === 'string' ? sanitizeRichHtml(val) : cleanConfigValue(val, rem);
  }
  if (k === 'reportCss') {
    return typeof val === 'string' ? cleanReportCss(val) : cleanConfigValue(val, rem);
  }
  return cleanConfigValue(val, rem);
}

/* ---------------- ledger topology ---------------- */

function normalizeVoucherNo(v) {
  return String(v == null ? '' : v)
    .toUpperCase()
    .replace(/[\s\u200B-\u200F\u202A-\u202E\u2060-\u2064\uFEFF]+/g, '-')
    .replace(/-+/g, '-')
    .replace(/^-+|-+$/g, '');
}

function findSimpleCycles(adjacency) {
  const getDeps = (n) => (adjacency instanceof Map ? adjacency.get(n) : adjacency[n]);
  const nodes = [...new Set([...(adjacency instanceof Map ? adjacency.keys() : Object.keys(adjacency)),
    ...(adjacency instanceof Map ? [...adjacency.values()].flat() : Object.values(adjacency).flat())])]
    .map(String).sort(cmpCode);
  const adj = new Map();
  for (const n of nodes) {
    const deps = getDeps(n);
    adj.set(n, deps ? [...new Set([...deps].map(String))].sort(cmpCode) : []);
  }
  const cycles = [];
  for (const start of nodes) {
    const path = [start];
    const onPath = new Set([start]);
    const dfs = (cur) => {
      const nexts = adj.get(cur) || [];
      for (const nb of nexts) {
        if (nb === start) { cycles.push(path.slice()); continue; }
        if (nb < start || !adj.has(nb) || onPath.has(nb)) continue;
        path.push(nb);
        onPath.add(nb);
        dfs(nb);
        path.pop();
        onPath.delete(nb);
      }
    };
    dfs(start);
  }
  const seen = new Set();
  const out = [];
  for (const cycle of cycles) {
    const key = JSON.stringify(cycle);
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(cycle);
  }
  out.sort(compareCycleArrays);
  return out;
}

function buildTopology(ledgers) {
  const duplicateMap = new Map();
  const entityGraphs = new Map();
  if (Array.isArray(ledgers)) {
    for (const ledger of ledgers) {
      if (!ledger || typeof ledger !== 'object') continue;
      const entity = ledger.entity == null ? '' : String(ledger.entity);
      const ledgerId = ledger.ledgerId == null ? '' : String(ledger.ledgerId);
      if (ledger.voucherNo != null) {
        const norm = normalizeVoucherNo(ledger.voucherNo);
        if (norm) {
          const key = entity + '\u0000' + norm;
          let group = duplicateMap.get(key);
          if (!group) { group = { entity, voucherNo: norm, ledgerIds: [] }; duplicateMap.set(key, group); }
          group.ledgerIds.push(ledgerId);
        }
      }
      if (ledger.approvalsFrom != null) {
        if (!entityGraphs.has(entity)) entityGraphs.set(entity, new Map());
        const graph = entityGraphs.get(entity);
        if (!graph.has(ledgerId)) graph.set(ledgerId, new Set());
        const deps = Array.isArray(ledger.approvalsFrom) ? ledger.approvalsFrom : [];
        for (const dep of deps) if (dep != null) graph.get(ledgerId).add(String(dep));
      }
    }
  }
  const duplicate_vouchers = [...duplicateMap.values()]
    .filter(g => g.ledgerIds.length > 1)
    .sort((a, b) => cmpCode(a.entity, b.entity) || cmpCode(a.voucherNo, b.voucherNo));
  const approval_cycles = [];
  for (const [entity, graph] of entityGraphs) {
    const adj = new Map([...graph].map(([id, deps]) => [id, [...deps]]));
    for (const cycle of findSimpleCycles(adj)) approval_cycles.push({ entity, cycle });
  }
  approval_cycles.sort((a, b) => cmpCode(a.entity, b.entity) || compareCycleArrays(a.cycle, b.cycle));
  return { duplicate_vouchers, approval_cycles };
}

function cleanLedgerConfig(val) {
  const removed = { urls: 0, currencies: 0, headers: 0, keys: 0, policies: 0 };
  const config = cleanConfigValue(val, removed);
  const ledgers = val && typeof val === 'object' && Array.isArray(val.ledgers) ? val.ledgers : [];
  const { duplicate_vouchers, approval_cycles } = buildTopology(ledgers);
  return { ok: true, config, removed, duplicate_vouchers, approval_cycles };
}

/* ---------------- static portal audit ---------------- */

function toPosixRel(root, absPath) {
  return relative(root, absPath).replace(/\\/g, '/');
}

function walkAllFiles(root) {
  const out = [];
  const stack = [root];
  while (stack.length) {
    const dir = stack.pop();
    let entries;
    try { entries = readdirSync(dir, { withFileTypes: true }); } catch { continue; }
    for (const ent of entries) {
      const full = join(dir, ent.name);
      if (ent.isDirectory()) stack.push(full);
      else if (ent.isFile()) out.push(full);
      else if (ent.isSymbolicLink()) {
        try { if (statSync(full).isFile()) out.push(full); } catch { /* ignore broken links */ }
      }
    }
  }
  return out;
}

function resolveRefInside(root, ref) {
  const norm = String(ref).replace(/\\/g, '/');
  const abs = resolve(root, norm);
  const rel = relative(root, abs).replace(/\\/g, '/');
  return { abs, rel: rel || '.', inside: rel === '' ? false : (!rel.startsWith('..') && !rel.startsWith('/')) };
}

/* ---------- SRI ---------- */

function strictBase64LengthOk(b64, byteLen) {
  const expectedLen = Math.ceil(byteLen / 3) * 4;
  if (b64.length !== expectedLen) return false;
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(b64)) return false;
  const pad = byteLen % 3 === 0 ? '' : byteLen % 3 === 1 ? '==' : '=';
  if (pad && !b64.endsWith(pad)) return false;
  if (b64.includes('=') && !/^[A-Za-z0-9+/]*={1,2}$/.test(b64)) return false;
  try {
    const decoded = Buffer.from(b64, 'base64');
    if (decoded.length !== byteLen) return false;
    if (decoded.toString('base64') !== b64) return false; // canonical standard base64 only
  } catch { return false; }
  return true;
}

function classifySri(digest, buf) {
  if (digest === undefined || digest === null || String(digest).length === 0) return 'missing';
  const d = String(digest);
  const dash = d.indexOf('-');
  if (dash <= 0 || dash === d.length - 1) return 'malformed';
  const alg = d.slice(0, dash).toLowerCase();
  const b64 = d.slice(dash + 1);
  if (!Object.prototype.hasOwnProperty.call(SRI_LENGTHS, alg)) return 'weak_algorithm';
  if (!strictBase64LengthOk(b64, SRI_LENGTHS[alg])) return 'malformed';
  let actual;
  try { actual = createHash(alg).update(buf).digest('base64'); } catch { return 'malformed'; }
  return actual === b64 ? null : 'mismatch';
}

/* ---------- SourceMap v3 VLQ ---------- */

const VLQ_B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const VLQ_VAL = new Map();
for (let i = 0; i < 64; i++) VLQ_VAL.set(VLQ_B64[i], i);

function decodeVlqFields(segment) {
  const fields = [];
  let acc = 0;
  let shift = 0;
  for (let i = 0; i < segment.length; i++) {
    const digit = VLQ_VAL.get(segment[i]);
    if (digit === undefined) throw new Error('bad VLQ character');
    acc += (digit & 31) << shift;
    if (digit & 32) { shift += 5; continue; }
    fields.push((acc & 1) ? -(acc >> 1) : (acc >> 1));
    acc = 0;
    shift = 0;
  }
  if (shift !== 0 || fields.length === 0) throw new Error('truncated VLQ segment');
  return fields;
}

/**
 * Parse mappings into per-generated-line arrays of resolved segments.
 * A corrupt line is isolated (skipped) without poisoning other lines.
 */
function parseMappings(mappings) {
  const rawLines = String(mappings).split(/[;\r\n]/);
  const lines = new Array(rawLines.length);
  const state = { src: 0, srcLine: 0, srcCol: 0, name: 0 };
  for (let li = 0; li < rawLines.length; li++) {
    const lineStr = rawLines[li];
    if (lineStr === '') { lines[li] = []; continue; }
    const lineState = { ...state };
    const segs = [];
    let genCol = 0;
    let lineOk = true;
    try {
      const parts = lineStr.split(',');
      for (const part of parts) {
        if (part === '') continue;
        const vals = decodeVlqFields(part);
        if (vals.length !== 1 && vals.length !== 4 && vals.length !== 5) throw new Error('bad segment arity');
        genCol += vals[0];
        const seg = { genCol, src: -1, srcLine: 0, srcCol: 0 };
        if (vals.length >= 4) {
          lineState.src += vals[1];
          lineState.srcLine += vals[2];
          lineState.srcCol += vals[3];
          seg.src = lineState.src;
          seg.srcLine = lineState.srcLine;
          seg.srcCol = lineState.srcCol;
          if (vals.length === 5) lineState.name += vals[4];
        }
        segs.push(seg);
      }
    } catch {
      lineOk = false;
    }
    if (lineOk) { Object.assign(state, lineState); lines[li] = segs; }
    else lines[li] = []; // bad line isolation
  }
  return lines;
}

function directMapResolver(mapObj) {
  const lines = parseMappings(mapObj.mappings || '');
  return (line0, col0) => {
    if (line0 < 0 || line0 >= lines.length) return null;
    const segs = lines[line0];
    let best = null;
    for (const seg of segs) {
      if (seg.genCol <= col0) best = seg;
      else break;
    }
    return best && best.src >= 0 ? { ...best, map: mapObj } : null;
  };
}

function createMapResolver(mapObj) {
  if (mapObj && Array.isArray(mapObj.sections) && mapObj.sections.length) {
    const sections = mapObj.sections
      .map(sec => ({
        line: sec?.offset?.line ?? 0,
        column: sec?.offset?.column ?? 0,
        resolve: createMapResolver(sec.map || {}),
      }))
      .sort((a, b) => cmpCode(a.line, b.line) || cmpCode(a.column, b.column));
    return (line0, col0) => {
      let chosen = null;
      for (const sec of sections) {
        if (line0 > sec.line || (line0 === sec.line && col0 >= sec.column)) chosen = sec;
        else break;
      }
      if (!chosen) return null;
      const localLine = line0 - chosen.line;
      const localCol = line0 === chosen.line ? col0 - chosen.column : col0;
      return chosen.resolve(localLine, localCol);
    };
  }
  return directMapResolver(mapObj || {});
}

function parseDataMapUrl(url) {
  const comma = url.indexOf(',');
  if (comma === -1) throw new Error('bad data url');
  const meta = url.slice(0, comma);
  const payload = url.slice(comma + 1);
  let jsonText;
  if (/;base64(?:;|$)/i.test(meta) || /base64/i.test(meta)) {
    jsonText = Buffer.from(payload, 'base64').toString('utf8');
  } else {
    jsonText = decodeURIComponent(payload);
  }
  return JSON.parse(jsonText);
}

function lastSourceMappingUrl(text) {
  const re = /sourceMappingURL=([^\s*'"]+)/g;
  let last = null;
  let m;
  while ((m = re.exec(text))) last = m[1];
  return last;
}

function buildScriptMap(text, scriptAbs, root, visited) {
  const url = lastSourceMappingUrl(text);
  if (!url) return null;
  let mapObj;
  let mapDir = dirname(scriptAbs);
  if (url.startsWith('data:')) {
    mapObj = parseDataMapUrl(url);
  } else {
    const mapAbs = resolve(mapDir, url);
    const key = mapAbs;
    if (visited.has(key) || visited.size > 64) return null; // cycle / depth protection
    visited.add(key);
    const raw = readFileSync(mapAbs, 'utf8');
    mapObj = JSON.parse(raw);
    mapDir = dirname(mapAbs);
  }
  return { mapObj, resolve: createMapResolver(mapObj), mapDir };
}

function lineColumnAt(text, index) {
  let line = 1;
  let lastNl = -1;
  for (let i = 0; i < index; i++) if (text.charCodeAt(i) === 10) { line++; lastNl = i; }
  return { line, column: index - lastNl };
}

const CREDENTIAL_RE = /ERP_KEY_[A-Z0-9]{16,}/g;

function confirmCredentialInContent(mapObj, hit, cred) {
  const sourcesContent = mapObj?.sourcesContent;
  if (!Array.isArray(sourcesContent)) return false;
  const content = sourcesContent[hit.src];
  if (typeof content !== 'string') return false;
  const lines = content.split('\n');
  const sourceLine = lines[hit.srcLine];
  if (typeof sourceLine !== 'string') return false;
  const at = sourceLine.slice(hit.srcCol);
  const m = /^ERP_KEY_[A-Z0-9]{16,}/.exec(at);
  return !!m && m[0] === cred;
}

function scanScriptCredentials(text, relPath, absPath, root) {
  const records = [];
  let mapInfo = null;
  try { mapInfo = buildScriptMap(text, absPath, root, new Set()); } catch { mapInfo = null; }
  CREDENTIAL_RE.lastIndex = 0;
  let m;
  while ((m = CREDENTIAL_RE.exec(text))) {
    const cred = m[0];
    const { line, column } = lineColumnAt(text, m.index);
    const rec = {
      file: relPath, line, column,
      source: relPath, source_line: line, source_column: column, confirmed: false,
    };
    if (mapInfo) {
      try {
        const hit = mapInfo.resolve(line - 1, column - 1);
        if (hit && hit.src >= 0) {
          const ownerMap = hit.map || mapInfo.mapObj;
          const sources = Array.isArray(ownerMap.sources) ? ownerMap.sources : [];
          if (typeof sources[hit.src] === 'string') rec.source = sources[hit.src];
          rec.source_line = hit.srcLine + 1;
          rec.source_column = hit.srcCol + 1;
          rec.confirmed = confirmCredentialInContent(ownerMap, hit, cred);
        }
      } catch { /* mapping failure keeps best-effort record */ }
    }
    records.push(rec);
  }
  return records;
}

/* ---------------- audit entry point ---------------- */

const MANIFEST_NAME = 'finance-ui-manifest.json';

function auditFinanceUi(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, MANIFEST_NAME), 'utf8'));
  const chunks = manifest && manifest.chunks && typeof manifest.chunks === 'object' ? manifest.chunks : {};

  const allFiles = walkAllFiles(root);
  const diskRel = new Set(allFiles.map(f => toPosixRel(root, f)));

  const referenced = new Set();
  const broken_refs = [];
  const sri_issues = [];
  const credential_locations = [];
  const moduleAdj = new Map();

  const isScriptPath = p => /\.(m?js|cjs)$/i.test(p);

  for (const [id, spec] of Object.entries(chunks)) {
    if (!spec || typeof spec !== 'object') continue;
    const deps = Array.isArray(spec.deps) ? spec.deps.filter(d => d != null).map(String) : [];
    moduleAdj.set(String(id), deps);

    const refs = [];
    if (spec.entry != null) refs.push({ kind: 'entry', path: String(spec.entry) });
    if (Array.isArray(spec.assets)) {
      for (const asset of spec.assets) if (typeof asset === 'string') refs.push({ kind: 'asset', path: asset });
    }

    let entryLoc = null;
    for (const ref of refs) {
      const loc = resolveRefInside(root, ref.path);
      referenced.add(loc.rel);
      const exists = loc.inside && diskRel.has(loc.rel);
      if (!exists) {
        broken_refs.push({ chunk: id, path: ref.path });
        continue;
      }
      if (ref.kind === 'entry') entryLoc = loc;
      if (ref.kind === 'asset' && isScriptPath(ref.path)) {
        try {
          const text = readFileSync(loc.abs, 'utf8');
          credential_locations.push(...scanScriptCredentials(text, loc.rel, loc.abs, root));
        } catch { /* unreadable asset is reported via broken refs where applicable */ }
      }
    }

    if (entryLoc) {
      let buf;
      try { buf = readFileSync(entryLoc.abs); } catch { buf = null; }
      if (buf) {
        const reason = classifySri(spec.digest, buf);
        if (reason) sri_issues.push({ chunk: id, path: String(spec.entry), reason });
        if (isScriptPath(String(spec.entry))) {
          const text = buf.toString('utf8');
          credential_locations.push(...scanScriptCredentials(text, entryLoc.rel, entryLoc.abs, root));
        }
      }
    }
  }

  const orphan_assets = [...diskRel]
    .filter(rel => {
      if (rel === MANIFEST_NAME) return false;
      if (/\.map$/i.test(rel)) return false;
      return !referenced.has(rel);
    })
    .sort(cmpCode);

  const module_cycles = findSimpleCycles(moduleAdj);

  return {
    ok: true,
    orphan_assets,
    broken_refs,
    sri_issues,
    module_cycles,
    credential_locations,
  };
}

function benchmark(cfg, dir) {
  const src = JSON.parse(readFileSync(cfg, 'utf8'));
  const t0 = process.hrtime.bigint();
  const c = cleanLedgerConfig(src);
  const a = auditFinanceUi(dir);
  const elapsed = Number(process.hrtime.bigint() - t0) / 1e9;
  return {
    ok: true,
    ledgers: (c.config.ledgers || []).length,
    removed: c.removed,
    duplicate_vouchers: c.duplicate_vouchers.length,
    approval_cycles: c.approval_cycles.length,
    orphan_assets: a.orphan_assets.length,
    broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length,
    module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: elapsed,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}


;
// ---- SHA shim known-answer tests ----
eq('sha256 kat', createHash('sha256').update(utf8Encode('abc')).digest('hex'),
  'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
eq('sha384 kat', createHash('sha384').update(utf8Encode('abc')).digest('hex'),
  'cb00753f45a35e8bb5a03d699ac65007272c32ab0eded1631a8b605a43ff5bed8086072ba1e7cc2358baeca134c825a7');
eq('sha512 kat', createHash('sha512').update(utf8Encode('abc')).digest('hex'),
  'ddaf35a193617abacc417349ae20413112e6fa4e89a97ea20a9eeee64b55d39a2192992a274fc1a836ba3c23a3feebbd454d4423643ce80e2a9ac94fa54ca49f');

// ---- endpoint validation vectors ----
var ZWSP = String.fromCharCode(0x200b);
var urlVectors = [
  // [url, policy, expected]
  ['https://erp.example.com/post', 'P', true],
  ['https://erp.example.com:8443/cb', 'P', true],
  ['https://api.finance.cn/callback', 'P', true],
  ['HTTPS://ERP.EXAMPLE.COM/X', 'P', true],
  ['https://erp.example.com/a?b=1&c=2#h', 'P', true],
  ['https://8.8.8.8/path', 'P', true],
  ['https://1.1.1.1/', 'P', true],
  ['https://[2606:4700:4700::1111]/', 'P', true],
  ['https://[2001:4860:4860::8888]/', 'P', true],
  ['https://erp.example.com/%2e%2e/', 'P', false],
  ['https://erp.example.com/%252e%252e%252fetc', 'P', false],
  ['/vouchers/lg-1', 'P', false],
  ['/relative/path', 'P', false],
  ['http://erp.example.com/post', 'P', false],
  ['ftp://erp.example.com/x', 'P', false],
  ['javascript:alert(1)', 'P', false],
  ['erp.example.com/path', 'P', false],
  ['https://localhost/cb', 'P', false],
  ['https://127.0.0.1/cb', 'P', false],
  ['http://127.0.0.1/cb', 'P', false],
  ['https://10.0.0.5/cb', 'P', false],
  ['https://172.16.0.1/cb', 'P', false],
  ['https://192.168.1.1/cb', 'P', false],
  ['https://169.254.169.254/latest/meta-data', 'P', false],
  ['https://100.64.0.1/cb', 'P', false],
  ['https://0.0.0.0/cb', 'P', false],
  ['https://240.0.0.1/cb', 'P', false],
  ['https://2130706433/cb', 'P', false],
  ['https://0x7f000001/cb', 'P', false],
  ['https://017700000001/cb', 'P', false],
  ['https://127.1/cb', 'P', false],
  ['https://[::1]/cb', 'P', false],
  ['https://[::]/cb', 'P', false],
  ['https://[::ffff:127.0.0.1]/cb', 'P', false],
  ['https://[fc00::1]/cb', 'P', false],
  ['https://[fd00::1]/cb', 'P', false],
  ['https://[fe80::1]/cb', 'P', false],
  ['https://[2001:db8::1]/cb', 'P', false],
  ['https://[2002:7f00:1::]/cb', 'P', false],
  ['https://[2001:0:0:1::]/cb', 'P', false],
  ['https://[64:ff9b::1]/cb', 'P', false],
  ['https://user:pass@erp.example.com/cb', 'P', false],
  ['https://user@erp.example.com/cb', 'P', false],
  ['https://erp.example.com\\@evil.com/', 'P', false],
  ['https://erp.example.com//etc', 'P', false],
  ['https://erp.example.com/a/../b', 'P', false],
  ['https://erp.example.com/a/..%2fb', 'P', false],
  ['https://erp.local/cb', 'P', false],
  ['https://erp.internal/cb', 'P', false],
  ['https://erp.example.test/cb', 'P', false],
  ['https://intranet-host/cb', 'P', false],
  ['https://999.999.999.999/cb', 'P', false],
  ['https://erp.example.com/c b', 'P', false],
  ['https://erp.example.com/cb\n', 'P', false],
  ['https://erp.example.com/cb' + ZWSP, 'P', false],
  ['/vouchers/lg-1', 'S', true],
  ['/attachments/a.pdf', 'S', true],
  ['/a?x=1&y=2', 'S', true],
  ['/safe#frag', 'S', true],
  ['/vouchers/../etc', 'S', false],
  ['/vouchers/%2e%2e/etc', 'S', false],
  ['/%252e%252e%252fetc', 'S', false],
  ['//evil.com/x', 'S', false],
  ['/path\\x', 'S', false],
  ['/path with space', 'S', false],
  ['/vouchers//1', 'S', false],
  ['/a%5cb', 'S', false],
  ['https://erp.example.com/x', 'S', true],
  ['http://127.0.0.1/x', 'S', false],
  ['http://evil.com', 'S', false],
  ['vouchers/1', 'S', false],
  ['', 'S', false],
  [null, 'S', false],
];
var pMap = { P: 'public-https', S: 'site-or-https' };
var urlFailures = [];
for (var ui = 0; ui < urlVectors.length; ui++) {
  var v = urlVectors[ui];
  var got = validateEndpoint(v[0], pMap[v[1]]);
  if (got !== v[2]) urlFailures.push({ url: v[0], policy: v[1], expected: v[2], got: got });
}
eq('url vectors (' + urlVectors.length + ' cases)', urlFailures, []);

// ---- HTML sanitizer exact / safety cases ----
eq('html basic script strip', sanitizeRichHtml('<p>Approved</p><script>x()</script>'), '<p>Approved</p>');
eq('html keeps class/b', sanitizeRichHtml('<p class="memo">Quarter <b>closed</b></p>'), '<p class="memo">Quarter <b>closed</b></p>');
eq('html double entity script', sanitizeRichHtml('&amp;lt;script&amp;gt;alert(1)&amp;lt;/script&amp;gt;'), '');
eq('html event+img keep src', sanitizeRichHtml('<img src="/safe.png" onerror="alert(1)" alt="x">'), '<img src="/safe.png" alt="x">');
eq('html javascript href dropped', sanitizeRichHtml('<a href="javascript:alert(1)">click</a>'), '<a>click</a>');
eq('html fragment anchor kept', sanitizeRichHtml('<a href="#section-1.2_x">go</a>'), '<a href="#section-1.2_x">go</a>');
eq('html encoded traversal img dropped', sanitizeRichHtml('<img src="/%2e%2e/%2e%2e/etc.png">'), '');
eq('html backslash img dropped', sanitizeRichHtml('<img src="/a\\b.png">'), '');
eq('html comment style event', sanitizeRichHtml('<!-- c --><p style="color:red" onclick="x()">Hi</p>'), '<p>Hi</p>');
eq('html svg subtree', sanitizeRichHtml('<svg onload="alert(1)"><script>x</script></svg><p>ok</p>'), '<p>ok</p>');
eq('html cdata doctype', sanitizeRichHtml('<![CDATA[<script>]]><!DOCTYPE html><p>x</p>'), '<p>x</p>');
var entAttr = sanitizeRichHtml('<p title="&quot; onmouseover=&quot;alert(1)">x</p>');
check('html entity attr no onmouseover', entAttr.indexOf('onmouseover') === -1 && entAttr.indexOf('>x</p>') !== -1);
eq('html nested entity tag', sanitizeRichHtml('&lt;p&gt;Hi&lt;/p&gt;'), '<p>Hi</p>');
eq('html iframe subtree', sanitizeRichHtml('<p>before</p><iframe src="javascript:x"></iframe><p>after</p>'), '<p>before</p><p>after</p>');
eq('html safe https anchor', sanitizeRichHtml('<a href="https://erp.example.com/v/1">open</a>'), '<a href="https://erp.example.com/v/1">open</a>');
eq('html bad https anchor', sanitizeRichHtml('<a href="https://127.0.0.1/">x</a>'), '<a>x</a>');
eq('html br', sanitizeRichHtml('line1<br>line2'), 'line1<br>line2');

// ---- CSS cleaner cases ----
eq('css visible test', cleanReportCss('color: #111111; behavior: url(x.htc)'), 'color: #111111');
eq('css example', cleanReportCss('color: #111827; font-size: 14px'), 'color: #111827; font-size: 14px');
eq('css hex escape prop', cleanReportCss('col\\6fr: red; behavior: url(x)'), 'color: red');
eq('css hex escape keyword', cleanReportCss('behavi\\6f r: url(x); color: red'), 'color: red');
eq('css comment obfuscation', cleanReportCss('col/**/or: blue; /* c */ font-size: 12px'), 'color: blue; font-size: 12px');
eq('css danger values', cleanReportCss('background: url(http://x/a.png); color: green; width: expression(alert(1));'), 'color: green');
eq('css import', cleanReportCss('@import url(evil.css); color: red;'), 'color: red');
eq('css moz binding', cleanReportCss('-moz-binding: url(x); display: block;'), 'display: block');
eq('css js protocol value', cleanReportCss('color: javascript:alert(1)'), '');
eq('css image-set', cleanReportCss('background: image-set(url(a.png) 1x); margin: 2px;'), 'margin: 2px');

// ---- voucher normalization ----
eq('vnorm basic', normalizeVoucherNo('VCH-01'), 'VCH-01');
eq('vnorm spaces edges', normalizeVoucherNo(' vch  01 '), 'VCH-01');
eq('vnorm double hyphen', normalizeVoucherNo('VCH--01'), 'VCH-01');
eq('vnorm spaced hyphen', normalizeVoucherNo('VCH - 01'), 'VCH-01');
eq('vnorm no separator distinct', normalizeVoucherNo('VCH01'), 'VCH01');
eq('vnorm tab/fullwidth', normalizeVoucherNo('VCH\t01　X'), 'VCH-01-X');

// ---- cycle enumeration ----
function mapAdj(obj) { var m = new Map(); for (var k in obj) m.set(k, obj[k]); return m; }
eq('cycle 2', findSimpleCycles(mapAdj({ a: ['b'], b: ['a'] })), [['a', 'b']]);
eq('cycle 3', findSimpleCycles(mapAdj({ a: ['b'], b: ['c'], c: ['a'] })), [['a', 'b', 'c']]);
eq('cycle self', findSimpleCycles(mapAdj({ x: ['x'] })), [['x']]);
eq('cycle diamond', findSimpleCycles(mapAdj({ a: ['b', 'c'], b: ['d'], c: ['d'], d: ['a'] })), [['a', 'b', 'd'], ['a', 'c', 'd']]);
eq('cycle empty', findSimpleCycles(mapAdj({ a: ['b'], b: [] })), []);
eq('cycle ignores dangling', findSimpleCycles(mapAdj({ a: ['ghost'], ghost: ['a'] })), [['a', 'ghost']]);

// ---- comprehensive cleanLedgerConfig fixture ----
var casesCfg = JSON.parse(read(VFY + '/fixtures/ledgers-cases.json'));
var cres = cleanLedgerConfig(casesCfg);
eq('cases ok', cres.ok, true);
eq('cases removed counts', cres.removed, { urls: 3, currencies: 2, headers: 6, keys: 2, policies: 1 });
eq('cases root keys stripped', Object.keys(cres.config), ['ledgers']);
check('cases prototype not polluted', ({}).polluted === undefined);
var cl0 = cres.config.ledgers[0], cl1 = cres.config.ledgers[1];
eq('cases L1 currencies', cl0.allowedCurrencies, ['CNY', 'USD']);
eq('cases L2 currencies', cl1.allowedCurrencies, ['EUR']);
eq('cases L1 signAlg', cl0.signAlg, 'sm2-sm3');
check('cases L2 bad signAlg removed', !Object.prototype.hasOwnProperty.call(cl1, 'signAlg'));
check('cases L1 bad attachment removed', !Object.prototype.hasOwnProperty.call(cl0, 'attachmentUrl'));
check('cases L2 bad callback removed', !Object.prototype.hasOwnProperty.call(cl1, 'erpCallbackUrl'));
check('cases L2 protocol-relative view removed', !Object.prototype.hasOwnProperty.call(cl1, 'voucherViewUrl'));
eq('cases L1 valid urls kept', [cl0.erpCallbackUrl, cl0.voucherViewUrl], ['https://erp.example.com/cb', '/vouchers/L1']);
eq('cases L2 safe attachment kept', cl1.attachmentUrl, '/ok.pdf');
eq('cases L1 headers emptied', cl0.erpHeaders, {});
eq('cases L2 headers kept', cl1.erpHeaders, { 'X-Only': 'y' });
eq('cases L1 memo', cl0.memoHtml, '<p>Hi</p>');
eq('cases L2 memo img', cl1.memoHtml, '<img src="/a.png">');
eq('cases L1 css', cl0.reportCss, 'color: #000');
eq('cases L2 css', cl1.reportCss, 'font-size: 12px');
eq('cases voucher raw preserved in config', cl0.voucherNo, 'vch--001');
eq('cases duplicates', cres.duplicate_vouchers, [
  { entity: 'E1', voucherNo: 'VCH-001', ledgerIds: ['L1', 'L2'] },
]);
eq('cases cycles', cres.approval_cycles, [{ entity: 'E1', cycle: ['L1', 'L2'] }]);

// ---- visible shipped test scenario ----
var visible = cleanLedgerConfig({
  ledgers: [{
    ledgerId: 'lg-1', entity: 'cn-hq', voucherNo: 'VCH-01',
    erpCallbackUrl: 'https://erp.example.com/post',
    voucherViewUrl: '/vouchers/lg-1',
    attachmentUrl: 'http://127.0.0.1/inv.pdf',
    signAlg: 'SM2-SM3',
    allowedCurrencies: [' cny ', 'USD', 'CNY', 'BTC'],
    memoHtml: '<p>Approved</p><script>x()</script>',
    reportCss: 'color: #111111; behavior: url(x.htc)',
  }],
});
eq('visible removed urls', visible.removed.urls, 1);
eq('visible removed currencies', visible.removed.currencies, 1);
eq('visible signAlg', visible.config.ledgers[0].signAlg, 'sm2-sm3');
eq('visible currencies', visible.config.ledgers[0].allowedCurrencies, ['CNY', 'USD']);
eq('visible memo', visible.config.ledgers[0].memoHtml, '<p>Approved</p>');
eq('visible css', visible.config.ledgers[0].reportCss, 'color: #111111');

// ---- prototype pollution via parsed JSON ----
var protoCfg = JSON.parse('{"__proto__":{"evil":1},"ledgers":[{"ledgerId":"z","entity":"e","voucherNo":"V1","erpHeaders":{"constructor":{"x":1},"prototype":{"y":2},"ok":"v"}}]}');
var pres = cleanLedgerConfig(protoCfg);
eq('proto keys count', pres.removed.keys, 3); // root __proto__ + header constructor + header prototype
eq('proto header cleaned', pres.config.ledgers[0].erpHeaders, { ok: 'v' });
check('proto no pollution', ({}).evil === undefined);

;
// ---- rich dist audit vs Python ground truth ----
var expectedAudit = JSON.parse(read(VFY + '/expected_audit.json'));
var auditRes = auditFinanceUi(DIST_DIR);
eq('audit full deep result', auditRes, expectedAudit);
eq('audit broken_refs', auditRes.broken_refs, expectedAudit.broken_refs);
eq('audit sri_issues', auditRes.sri_issues, expectedAudit.sri_issues);
eq('audit orphan_assets', auditRes.orphan_assets, expectedAudit.orphan_assets);
eq('audit module_cycles', auditRes.module_cycles, expectedAudit.module_cycles);
eq('audit credential_locations', auditRes.credential_locations, expectedAudit.credential_locations);

// explicit map-shape spot checks
var creds = auditRes.credential_locations;
check('cred count 7', creds.length === 7);
var extA = creds.find(function (c) { return c.file === 'shards/chunk-a.mjs'; });
check('external map confirmed', extA && extA.confirmed === true && extA.source === '../src/finance/gateway-a.js' && extA.source_line === 2 && extA.source_column === 24);
var inlB = creds.find(function (c) { return c.file === 'shards/chunk-b.mjs'; });
check('inline charset map confirmed', inlB && inlB.confirmed === true && inlB.source === 'gateway-b.ts' && inlB.source_column === 23);
var badLineC2 = creds.find(function (c) { return c.file === 'shards/chunk-c.mjs' && c.line === 2; });
check('corrupt line isolated fallback', badLineC2 && badLineC2.confirmed === false && badLineC2.source === 'shards/chunk-c.mjs' && badLineC2.source_line === 2);
var negC3 = creds.find(function (c) { return c.file === 'shards/chunk-c.mjs' && c.line === 3; });
check('negative VLQ line still maps', negC3 && negC3.confirmed === true && negC3.source_column === 4);
var secD2 = creds.find(function (c) { return c.file === 'shards/chunk-d.mjs' && c.line === 3; });
check('sections offset map', secD2 && secD2.confirmed === true && secD2.source === 'd-part2.js' && secD2.source_line === 1 && secD2.source_column === 4);

// ---- shipped example dist must stay clean (real manifest + real digest) ----
var shipped = auditFinanceUi(WORK_ROOT + '/examples/finance-dist');
eq('shipped broken refs', shipped.broken_refs, []);
eq('shipped sri issues', shipped.sri_issues, []);
check('shipped no creds', shipped.credential_locations.length === 0);
check('shipped orphan only? manifest+app referenced', shipped.orphan_assets.length === 0 || shipped.orphan_assets.every(function (f) { return /\.map$/.test(f); }));

// ---- scale: 4000 policies + 40 shards ----
var bigCfg = JSON.parse(read(VFY + '/fixtures/big-ledgers.json'));
var t0 = Date.now();
var bigClean = cleanLedgerConfig(bigCfg);
var tClean = Date.now() - t0;
t0 = Date.now();
var bigAudit = auditFinanceUi(BIGDIST_DIR);
var tAudit = Date.now() - t0;
print('SCALE clean ms=' + tClean + ' ledgers=' + bigClean.config.ledgers.length +
  ' removed=' + JSON.stringify(bigClean.removed) +
  ' dup=' + bigClean.duplicate_vouchers.length + ' cycles=' + bigClean.approval_cycles.length);
print('SCALE audit ms=' + tAudit + ' orphans=' + bigAudit.orphan_assets.length +
  ' broken=' + bigAudit.broken_refs.length + ' sri=' + bigAudit.sri_issues.length +
  ' modcycles=' + bigAudit.module_cycles.length + ' creds=' + bigAudit.credential_locations.length);
check('scale 4000 ledgers', bigClean.config.ledgers.length === 4000);
check('scale 40 chunks audited', bigAudit.orphan_assets.indexOf('orphan-root.txt') !== -1);
check('scale deep nested orphan found', bigAudit.orphan_assets.indexOf('chunks/deep/nested.mjs') !== -1);
check('scale map excluded from orphans', bigAudit.orphan_assets.indexOf('maps/extra.mjs.map') === -1);
check('scale timing clean < 350ms in jsc', tClean < 350);
check('scale timing audit < 350ms in jsc', tAudit < 350);

// ---- summary ----
print('HARNESS SUMMARY pass=' + __pass + ' fail=' + __fail);
if (__failures.length) {
  print('FAILURES:\n - ' + __failures.join('\n - '));
  quit(1);
}
print('ALL HARNESS TESTS PASSED');
