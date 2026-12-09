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
