import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { performance } from "node:perf_hooks";

/* ============================================================
 * Shared helpers
 * ============================================================ */

const POLLUTION_KEYS = new Set(["__proto__", "constructor", "prototype"]);
const REQUIRED_STRIP = ["X-Forwarded-For", "X-Original-URL", "X-Rewrite-URL"];
const FORBIDDEN_REQ_HEADERS = new Set([
  "host", "transfer-encoding", "content-length", "connection", "keep-alive",
  "proxy-authorization", "x-forwarded-for", "x-real-ip",
  "x-original-url", "x-rewrite-url",
]);

function isPlainObject(v) {
  if (v === null || typeof v !== "object") return false;
  const p = Object.getPrototypeOf(v);
  return p === Object.prototype || p === null;
}

function deepClone(v) {
  if (Array.isArray(v)) {
    const a = new Array(v.length);
    for (let i = 0; i < v.length; i++) a[i] = deepClone(v[i]);
    return a;
  }
  if (isPlainObject(v)) {
    const o = {};
    for (const k of Object.keys(v)) o[k] = deepClone(v[k]);
    return o;
  }
  return v;
}

function stripPollutionKeys(obj) {
  let n = 0;
  for (const k of Object.keys(obj)) {
    if (POLLUTION_KEYS.has(k)) {
      delete obj[k];
      n++;
    }
  }
  return n;
}

/* ============================================================
 * clean: path / upstream validation
 * ============================================================ */

// True when the string contains traversal / encoding / bypass markers.
function hasPathBypass(s) {
  if (typeof s !== "string" || s.length === 0) return false;
  const low = s.toLowerCase();
  if (low.indexOf("%2e%2e") >= 0 || low.indexOf("%2f") >= 0 || low.indexOf("%5c") >= 0) return true;
  if (low.indexOf("..") >= 0 || low.indexOf("%00") >= 0 || low.indexOf("\\0") >= 0) return true;
  if (s.indexOf("\\") >= 0 || s.indexOf("//") >= 0 || s.indexOf("\0") >= 0 ||
      s.indexOf("\r") >= 0 || s.indexOf("\n") >= 0) return true;
  return false;
}

// Numeric IPv4 in decimal / octal / hex, 1-4 parts -> 4 canonical bytes or null.
function parseIpV4Literal(h) {
  const parts = h.split(".");
  if (parts.length < 1 || parts.length > 4) return null;
  const nums = [];
  for (const p of parts) {
    if (p === "") return null;
    let val;
    if (/^0x[0-9a-f]+$/i.test(p)) val = parseInt(p.slice(2), 16);
    else if (/^0[0-7]+$/.test(p)) val = parseInt(p, 8);
    else if (/^[0-9]+$/.test(p)) val = parseInt(p, 10);
    else return null;
    if (!Number.isSafeInteger(val) || val < 0 || val > 0xffffffff) return null;
    nums.push(val);
  }
  const bytes = [0, 0, 0, 0];
  if (nums.length === 1) {
    const v = nums[0];
    bytes[0] = (v >>> 24) & 255; bytes[1] = (v >>> 16) & 255;
    bytes[2] = (v >>> 8) & 255; bytes[3] = v & 255;
  } else if (nums.length === 2) {
    if (nums[0] > 255 || nums[1] > 0xffffff) return null;
    bytes[0] = nums[0];
    const v = nums[1];
    bytes[1] = (v >>> 16) & 255; bytes[2] = (v >>> 8) & 255; bytes[3] = v & 255;
  } else if (nums.length === 3) {
    if (nums[0] > 255 || nums[1] > 255 || nums[2] > 0xffff) return null;
    bytes[0] = nums[0]; bytes[1] = nums[1];
    const v = nums[2];
    bytes[2] = (v >>> 8) & 255; bytes[3] = v & 255;
  } else {
    for (let i = 0; i < 4; i++) {
      if (nums[i] > 255) return null;
      bytes[i] = nums[i];
    }
  }
  return bytes;
}

// IPv6 literal without brackets -> 8 16-bit groups or null.
function parseIpV6Literal(h0) {
  let s = h0;
  const z = s.indexOf("%");
  if (z >= 0) s = s.slice(0, z);
  if (s === "") return null;
  let v4tail = null;
  const lastColon = s.lastIndexOf(":");
  if (lastColon >= 0 && s.slice(lastColon + 1).indexOf(".") >= 0) {
    const v4 = parseIpV4Literal(s.slice(lastColon + 1));
    if (!v4) return null;
    v4tail = [((v4[0] << 8) | v4[1]) & 0xffff, ((v4[2] << 8) | v4[3]) & 0xffff];
    s = s.slice(0, lastColon + 1) + "0:0";
  }
  const dc = s.indexOf("::");
  let head, tail;
  if (dc >= 0) {
    if (s.indexOf("::", dc + 1) >= 0) return null;
    head = dc === 0 ? [] : s.slice(0, dc).split(":");
    tail = (dc + 2 === s.length) ? [] : s.slice(dc + 2).split(":");
  } else {
    head = s.split(":");
    tail = [];
  }
  const groups = [];
  for (const g of head) {
    if (!/^[0-9a-f]{1,4}$/i.test(g)) return null;
    groups.push(parseInt(g, 16));
  }
  if (dc >= 0) {
    const fill = 8 - head.length - tail.length;
    if (fill < 0) return null;
    for (let i = 0; i < fill; i++) groups.push(0);
  } else if (groups.length !== 8 || tail.length !== 0) {
    return null;
  }
  for (const g of tail) {
    if (!/^[0-9a-f]{1,4}$/i.test(g)) return null;
    groups.push(parseInt(g, 16));
  }
  if (v4tail) {
    if (groups.length !== 8) return null;
    groups[6] = v4tail[0];
    groups[7] = v4tail[1];
  }
  return groups.length === 8 ? groups : null;
}

function isBlockedV4(b) {
  if (b[0] === 10) return true;                                    // 10/8
  if (b[0] === 127) return true;                                   // loopback
  if (b[0] === 0) return true;                                     // 0.0.0.0/8
  if (b[0] === 169 && b[1] === 254) return true;                   // link-local / metadata
  if (b[0] === 172 && b[1] >= 16 && b[1] <= 31) return true;       // 172.16/12
  if (b[0] === 192 && b[1] === 168) return true;                   // 192.168/16
  if (b[0] === 100 && b[1] >= 64 && b[1] <= 127) return true;      // CGNAT 100.64/10
  if (b[0] >= 224) return true;                                    // multicast / reserved
  if (b[0] === 192 && b[1] === 0 && (b[2] === 0 || b[2] === 2)) return true;
  if (b[0] === 198 && (b[1] === 18 || b[1] === 19)) return true;   // benchmarking
  if (b[0] === 198 && b[1] === 51 && b[2] === 100) return true;
  return false;
}

function isBlockedIpOrHost(host0) {
  if (host0 === "") return true;
  const h = host0.toLowerCase();

  // Cloud metadata / internal naming
  if (h === "localhost" || h.endsWith(".localhost") ||
      h.endsWith(".internal") || h === "metadata" || h.endsWith(".metadata") ||
      h.endsWith(".internal.cloudapp.net") || h.endsWith(".cluster.local")) {
    return true;
  }

  // Fast accept: ordinary DNS names (letters/hyphens/dots) with no IP-literal chars.
  if (h.indexOf(":") < 0 && h.indexOf(".") >= 0 && /^[a-z][a-z0-9.-]*$/.test(h) &&
      !/^[0-9a-fx.]+$/.test(h)) {
    return false;
  }

  // IPv6 literal
  if (h.indexOf(":") >= 0) {
    const g = parseIpV6Literal(h);
    if (!g) return true;
    if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 &&
        g[4] === 0 && g[5] === 0 && g[6] === 0 && (g[7] === 0 || g[7] === 1)) return true;
    if ((g[0] & 0xfe00) === 0xfc00) return true;                    // ULA fc00::/7
    if ((g[0] & 0xffc0) === 0xfe80) return true;                    // link-local
    if ((g[0] & 0xff00) === 0xff00) return true;                    // multicast
    if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0xffff) {
      return isBlockedV4([(g[4] >>> 8) & 255, g[4] & 255, (g[5] >>> 8) & 255, g[5] & 255]);
    }
    if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0xffff) {
      // SIIT / IPv4-translatable ::ffff:0:a.b.c.d
      return isBlockedV4([(g[6] >>> 8) & 255, g[6] & 255, (g[7] >>> 8) & 255, g[7] & 255]);
    }
    if (g[0] === 0x2002) {                                          // 6to4
      return isBlockedV4([(g[1] >>> 8) & 255, g[1] & 255, (g[2] >>> 8) & 255, g[2] & 255]);
    }
    return false;
  }

  // Numeric IPv4 in non-canonical encodings
  if (h.indexOf(".") >= 0 && /^[0-9a-fx.]+$/i.test(h)) {
    const b = parseIpV4Literal(h);
    if (!b) return true;
    return isBlockedV4(b);
  }
  if (/^(0x[0-9a-f]+|[0-9]+)$/i.test(h)) {
    const v = h.charCodeAt(0) === 48 && h[1] && h[1].toLowerCase() === "x"
      ? parseInt(h.slice(2), 16) : parseInt(h, 10);
    if (!Number.isSafeInteger(v) || v > 0xffffffff) return true;
    return isBlockedV4([(v >>> 24) & 255, (v >>> 16) & 255, (v >>> 8) & 255, v & 255]);
  }
  return false;
}

// Public https URL, no userinfo, host not private / loopback / metadata.
function isPublicHttpsUrl(u) {
  if (typeof u !== "string" || u.length < 9 || !u.startsWith("https://")) return false;
  const rest = u.slice(8);
  const slash = rest.indexOf("/");
  const authority = slash >= 0 ? rest.slice(0, slash) : rest;
  if (authority === "" || authority.indexOf("@") >= 0 ||
      authority.indexOf("?") >= 0 || authority.indexOf("#") >= 0) return false;
  let host = authority;
  if (host[0] === "[") {
    const end = host.indexOf("]");
    if (end < 0) return false;
    const after = host.slice(end + 1);
    if (after !== "" && !/^:\d+$/.test(after)) return false;
    host = host.slice(1, end);
  } else {
    const colon = host.indexOf(":");
    if (colon >= 0) {
      if (!/^\d+$/.test(host.slice(colon + 1))) return false;
      host = host.slice(0, colon);
    }
  }
  if (host === "" || host.indexOf(" ") >= 0 || host.indexOf("\\") >= 0 || host.indexOf("/") >= 0) return false;
  return !isBlockedIpOrHost(host);
}

/* ============================================================
 * clean: header / error-page hardening
 * ============================================================ */

const NAMED_ENTITIES = {
  amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " ",
  colon: ":", slash: "/", backslash: "\\", equals: "=", grave: "`", tab: "\t",
};

function decodeEntities(s) {
  return s.replace(/&#(x?[0-9a-fA-F]+);?/g, (m, hex) => {
    const code = hex[0].toLowerCase() === "x" ? parseInt(hex.slice(1), 16) : parseInt(hex, 10);
    if (!Number.isFinite(code) || code > 0x10ffff) return "";
    try { return String.fromCodePoint(code); } catch { return ""; }
  }).replace(/&([a-zA-Z][a-zA-Z0-9]{1,15});?/g, (m, name) => {
    const k = name.toLowerCase();
    return Object.prototype.hasOwnProperty.call(NAMED_ENTITIES, k) ? NAMED_ENTITIES[k] : m;
  });
}

const COMMENTS_RE = /<!--[\s\S]*?-->|<!\[CDATA\[[\s\S]*?\]\]>|<\?[\s\S]*?\?>/g;
const DANGEROUS_TAGS_RE = /<\s*\/?\s*(script|iframe|object|embed|applet|form|svg|math|link|meta|base|frame|frameset|xml)\b[^>]*>?/gi;
const PAIRED_DANGEROUS_RE = /<\s*(script|iframe|object|embed|applet|form|svg|math|frame|frameset|xml)\b[^>]*>[\s\S]*?<\s*\/\s*\1\s*>/gi;
const ON_ATTR_RE = /\son[a-z]+\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi;
const URL_ATTR_RE = /\s(href|src|xlink:href|action|formaction|poster|data|background|manifest)\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi;
const STYLE_ATTR_RE = /\sstyle\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi;
const NEEDS_SANITIZE_RE = /<!--|<!\[CDATA|<\?|<\s*\/?\s*(script|iframe|object|embed|applet|form|svg|math|link|meta|base|frame|frameset|xml)\b|\son[a-z]+\s*=|\s(href|src|xlink:href|action|formaction|poster|data|background|manifest)\s*=|\sstyle\s*=/i;

function attrValue(raw) {
  let v = raw.trim();
  if ((v[0] === '"' && v.endsWith('"')) || (v[0] === "'" && v.endsWith("'"))) v = v.slice(1, -1);
  return v;
}

function isDangerousUrlAttr(raw) {
  const stripped = decodeEntities(attrValue(raw)).trim().toLowerCase()
    .replace(/[\x00-\x20]+/g, "")
    .replace(/^[`'"]+/, "");
  if (/^(javascript|vbscript|livescript|mocha|ecmascript|jscript)\s*:/.test(stripped)) return true;
  const dm = /^data\s*:\s*([a-z0-9/+.-]*?)(;|,)/.exec(stripped);
  if (dm) {
    const mime = dm[1];
    if (mime === "" || mime.indexOf("html") >= 0 || mime.indexOf("xml") >= 0 ||
        mime.indexOf("javascript") >= 0 || mime.indexOf("ecmascript") >= 0 ||
        mime.indexOf("x-www-form-urlencoded") >= 0) return true;
  }
  return false;
}

function isDangerousStyle(raw) {
  const d = decodeEntities(attrValue(raw)).toLowerCase();
  return d.indexOf("expression(") >= 0 || d.indexOf("javascript:") >= 0 ||
    d.indexOf("vbscript:") >= 0 || d.indexOf("@import") >= 0 || d.indexOf("url(") >= 0 ||
    d.indexOf("behavior:") >= 0 || d.indexOf("-moz-binding") >= 0;
}

function sanitizeHtml(input) {
  if (typeof input !== "string" || !NEEDS_SANITIZE_RE.test(input)) return input;
  let prev;
  let cur = input;
  for (let i = 0; i < 12; i++) {
    prev = cur;
    cur = cur.replace(COMMENTS_RE, "");
    cur = cur.replace(PAIRED_DANGEROUS_RE, "");
    cur = cur.replace(DANGEROUS_TAGS_RE, "");
    cur = cur.replace(ON_ATTR_RE, "");
    cur = cur.replace(URL_ATTR_RE, (m, name, val) => (isDangerousUrlAttr(val) ? "" : m));
    cur = cur.replace(STYLE_ATTR_RE, (m, val) => (isDangerousStyle(val) ? "" : m));
    if (cur === prev) break;
  }
  return cur;
}

/* ============================================================
 * clean: main routine
 * ============================================================ */

function cleanConfig(input) {
  let blocked_routes = 0;
  let hardened_auth = 0;
  let blocked_headers = 0;
  let sanitized_pages = 0;

  if (isPlainObject(input)) sanitized_pages += stripPollutionKeys(input);

  const inRoutes = Array.isArray(input?.routes) ? input.routes : [];
  const routes = [];

  for (const r0 of inRoutes) {
    const r = deepClone(r0);
    if (!isPlainObject(r)) {
      blocked_routes++;
      continue;
    }

    // 1. path traversal / encoded slash / null byte / double slash + upstream SSRF
    if (hasPathBypass(r.path) || hasPathBypass(r.rewrite)) {
      blocked_routes++;
      continue;
    }
    if (!isPublicHttpsUrl(r.upstream)) {
      blocked_routes++;
      continue;
    }

    // 4a. prototype-pollution keys on the route and its addHeaders
    sanitized_pages += stripPollutionKeys(r);
    if (isPlainObject(r.addHeaders)) sanitized_pages += stripPollutionKeys(r.addHeaders);

    // 2. auth / rate limit / cors / mandatory strip headers
    const auth = typeof r.authMode === "string" ? r.authMode.toLowerCase() : "";
    if (auth !== "mtls" && auth !== "oidc" && auth !== "jwt-rs256") {
      r.authMode = "oidc";
      hardened_auth++;
    }

    const rl = r.rateLimitPerMin;
    if (typeof rl !== "number" || !Number.isFinite(rl) || rl <= 0 || rl > 10000) {
      r.rateLimitPerMin = 1000;
      hardened_auth++;
    }

    if (r.corsOrigin !== undefined && !isPublicHttpsUrl(r.corsOrigin)) {
      r.corsOrigin = "https://console.public.test";
      hardened_auth++;
    }

    if (!Array.isArray(r.stripHeaders)) {
      r.stripHeaders = [...REQUIRED_STRIP];
      hardened_auth += REQUIRED_STRIP.length;
    } else {
      const have = new Set();
      for (const h of r.stripHeaders) if (typeof h === "string") have.add(h.toLowerCase());
      for (const need of REQUIRED_STRIP) {
        if (!have.has(need.toLowerCase())) {
          r.stripHeaders.push(need);
          hardened_auth++;
        }
      }
    }

    // 3. header smuggling / forged proxy headers / CRLF injection
    if (isPlainObject(r.addHeaders)) {
      const cleaned = {};
      for (const [k, v] of Object.entries(r.addHeaders)) {
        const vs = typeof v === "string" ? v : String(v ?? "");
        if (k.indexOf("\r") >= 0 || k.indexOf("\n") >= 0 ||
            vs.indexOf("\r") >= 0 || vs.indexOf("\n") >= 0 ||
            FORBIDDEN_REQ_HEADERS.has(k.toLowerCase())) {
          blocked_headers++;
          continue;
        }
        cleaned[k] = v;
      }
      r.addHeaders = cleaned;
    }

    // 4b. error-page XSS / nested script payloads
    if (typeof r.errorPageHtml === "string") {
      const out = sanitizeHtml(r.errorPageHtml);
      if (out !== r.errorPageHtml) {
        r.errorPageHtml = out;
        sanitized_pages++;
      }
    }

    routes.push(r);
  }

  if (isPlainObject(input) && typeof input.errorPageHtml === "string") {
    const out = sanitizeHtml(input.errorPageHtml);
    if (out !== input.errorPageHtml) {
      input.errorPageHtml = out;
      sanitized_pages++;
    }
  }

  return {
    ok: true,
    routes_kept: routes.length,
    blocked_routes,
    hardened_auth,
    blocked_headers,
    sanitized_pages,
    config: { routes },
  };
}

/* ============================================================
 * audit: filesystem helpers
 * ============================================================ */

function safeJoin(root, rel) {
  if (typeof rel !== "string" || rel === "" || rel.indexOf("\0") >= 0) return null;
  if (path.isAbsolute(rel)) return null;
  const resolved = path.resolve(root, rel);
  const rootResolved = path.resolve(root) + path.sep;
  if (resolved !== path.resolve(root) && !resolved.startsWith(rootResolved)) return null;
  return resolved;
}

function walkFiles(dir) {
  const out = [];
  const stack = [dir];
  while (stack.length) {
    const d = stack.pop();
    let entries;
    try {
      entries = fs.readdirSync(d, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const e of entries) {
      const full = path.join(d, e.name);
      if (e.isDirectory()) stack.push(full);
      else if (e.isFile()) out.push(full);
    }
  }
  return out;
}

/* ============================================================
 * audit: all elementary simple cycles, canonical rotation
 * ============================================================ */

function findCycles(plugins) {
  const ids = Object.keys(plugins).sort();
  const adj = new Map();
  for (const id of ids) {
    const links = plugins[id]?.links;
    const set = new Set();
    if (Array.isArray(links)) for (const l of links) if (typeof l === "string" && l in plugins) set.add(l);
    adj.set(id, [...set].sort());
  }
  const cycles = new Set();
  const stack = [];
  const onStack = new Set();

  function rotateMin(nodes) {
    let mi = 0;
    for (let i = 1; i < nodes.length; i++) if (nodes[i] < nodes[mi]) mi = i;
    const rot = nodes.slice(mi).concat(nodes.slice(0, mi));
    return rot.join("->") + "->" + rot[0];
  }

  function dfs(u, start) {
    stack.push(u);
    onStack.add(u);
    for (const v of adj.get(u)) {
      if (v < start) continue; // canonical: smallest node is the cycle head
      if (v === start) cycles.add(rotateMin(stack.slice()));
      else if (!onStack.has(v)) dfs(v, start);
    }
    stack.pop();
    onStack.delete(u);
  }

  for (const s of ids) dfs(s, s);
  return [...cycles].sort();
}

/* ============================================================
 * audit: strong SRI checks for ingress / auth / panel stages
 * ============================================================ */

function checkSri(id, p, absFile) {
  const stage = typeof p.stage === "string" ? p.stage : "";
  if (stage !== "ingress" && stage !== "auth" && stage !== "panel") return null;
  const integrity = p.integrity;
  if (typeof integrity !== "string" || integrity.trim() === "") return id + ":missing";
  const m = /^([a-zA-Z0-9.+-]+)-([A-Za-z0-9+/=]+)$/.exec(integrity.trim());
  if (!m) return id + ":weak";
  const algo = m[1].toLowerCase();
  if (algo !== "sha384" && algo !== "sha512") return id + ":weak";
  let body;
  try {
    body = fs.readFileSync(absFile);
  } catch {
    return id + ":mismatch";
  }
  const expect = algo + "-" + crypto.createHash(algo).update(body).digest("base64");
  return expect === integrity.trim() ? null : id + ":mismatch";
}

/* ============================================================
 * audit: source-map VLQ decoding and secret tracing
 * ============================================================ */

const B64CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const B64MAP = (() => {
  const m = new Map();
  for (let i = 0; i < B64CHARS.length; i++) m.set(B64CHARS[i], i);
  return m;
})();

function decodeVlqMappings(mapping) {
  const lines = mapping.split(";");
  const result = [];
  let srcLine = 0, srcCol = 0, srcIdx = 0;
  for (let lineNo = 0; lineNo < lines.length; lineNo++) {
    let genCol = 0;
    const segs = [];
    const line = lines[lineNo];
    if (line) {
      for (const f of line.split(",")) {
        let i = 0;
        const vals = [];
        while (i < f.length) {
          let shift = 0, cont = 1, acc = 0;
          do {
            const d = B64MAP.get(f[i++]);
            if (d === undefined) { cont = 0; break; }
            acc += (d & 31) << shift;
            cont = d & 32;
            shift += 5;
          } while (cont);
          const neg = acc & 1;
          acc >>= 1;
          vals.push(neg ? -acc : acc);
        }
        if (!vals.length) continue;
        genCol += vals[0];
        const seg = { genCol };
        if (vals.length >= 4) {
          srcIdx += vals[1];
          srcLine += vals[2];
          srcCol += vals[3];
          seg.srcIdx = srcIdx;
          seg.srcLine = srcLine;
          seg.srcCol = srcCol;
        }
        segs.push(seg);
      }
    }
    result.push(segs);
  }
  return result;
}

function mapGenerated(decoded, line, col, sources) {
  if (line < 0 || line >= decoded.length) return null;
  let best = null;
  for (const s of decoded[line]) {
    if (s.genCol <= col) best = s;
    else break;
  }
  if (!best || best.srcIdx === undefined) return null;
  const origSource = sources[best.srcIdx];
  if (typeof origSource !== "string") return null;
  return { origSource, origLine: best.srcLine, origCol: best.srcCol };
}

function flattenIndexMap(map) {
  const sections = map.sections;
  if (!Array.isArray(sections)) return null;
  const sources = [];
  const decodedLines = [];
  for (const sec of sections) {
    const off = sec.offset || {};
    const lineOff = off.line || 0;
    const colOff = off.column || 0;
    const inner = sec.map;
    if (!inner || typeof inner !== "object" || typeof inner.mappings !== "string") continue;
    const innerSources = Array.isArray(inner.sources) ? inner.sources : [];
    const base = sources.length;
    for (const s of innerSources) sources.push(s);
    const decoded = decodeVlqMappings(inner.mappings);
    for (let ln = 0; ln < decoded.length; ln++) {
      const target = lineOff + ln;
      while (decodedLines.length <= target) decodedLines.push([]);
      for (const seg of decoded[ln]) {
        const clone = { genCol: seg.genCol + (ln === 0 ? colOff : 0) };
        if (seg.srcIdx !== undefined) {
          clone.srcIdx = base + seg.srcIdx;
          clone.srcLine = seg.srcLine;
          clone.srcCol = seg.srcCol + (ln === 0 ? colOff : 0);
        }
        decodedLines[target].push(clone);
      }
      decodedLines[target].sort((a, b) => a.genCol - b.genCol);
    }
  }
  return { sources, decoded: decodedLines };
}

// Keyword casing handled inline (no /i flag) so the ALL-CAPS underscore prefix
// stays strictly uppercase and rejects lowercase glued words like notsecret/x_secret.
const SECRET_KW = "(?:[sS][eE][cC][rR][eE][tT]|[tT][oO][kK][eE][nN]|api[a-zA-Z]*[kK][eE][yY]|" +
  "[aA][cC][cC][eE][sS][sS][_-]?[kK][eE][yY](?:[_-]?[iI][dD])?|" +
  "[cC][lL][iI][eE][nN][tT][_-]?[sS][eE][cC][rR][eE][tT]|" +
  "[pP][aA][sS][sS][wW][oO][rR][dD]|[pP][aA][sS][sS][wW][dD]|[pP][wW][dD]|" +
  "[cC][rR][eE][dD][eE][nN][tT][iI][aA][lL]|" +
  "[pP][rR][iI][vV][aA][tT][eE][_-]?[kK][eE][yY]|" +
  "[aA][uU][tT][hH][_-]?[tT][oO][kK][eE][nN]|" +
  "[sS][eE][sS][sS][iI][oO][nN][_-]?[kK][eE][yY])";
const SECRET_RE = new RegExp(
  "(?:^|[^A-Za-z0-9_.-])(" +
  "(?:[A-Za-z0-9-]+\\.)+" + SECRET_KW + "[A-Za-z0-9_.-]*" +
  "|(?:[A-Z0-9-]+_)*" + SECRET_KW + "[A-Za-z0-9_.-]*" +
  ")\\s*[:=]\\s*(?:\"([^\"\\r\\n]{3,})\"|'([^'\\r\\n]{3,})'|([^\\s;'\"]{3,}))", "g");

function lineColOf(content, index) {
  let line = 0, col = 0;
  for (let i = 0; i < index; i++) {
    if (content[i] === "\n") { line++; col = 0; }
    else col++;
  }
  return { line, col };
}

function extractSourceMap(bundleAbs, bundleContent) {
  const m = /\/\/[#@]\s*sourceMappingURL=([^\s\r\n*]+)/.exec(bundleContent);
  if (!m) return null;
  let url = m[1].trim().replace(/\*\/\s*$/, "");
  let map = null;
  const inline = /^data:application\/json(?:;[^,]*)?;base64,(.+)$/i.exec(url);
  if (inline) {
    try { map = JSON.parse(Buffer.from(inline[1], "base64").toString("utf8")); } catch { return null; }
  } else {
    const q = url.indexOf("?");
    if (q >= 0) url = url.slice(0, q);
    const h = url.indexOf("#");
    if (h >= 0) url = url.slice(0, h);
    const mapAbs = safeJoin(path.dirname(bundleAbs), url);
    if (!mapAbs) return null;
    try { map = JSON.parse(fs.readFileSync(mapAbs, "utf8")); } catch { return null; }
  }
  if (!map || typeof map !== "object") return null;
  if (Array.isArray(map.sections)) return flattenIndexMap(map);
  if (typeof map.mappings !== "string" || !Array.isArray(map.sources)) return null;
  return { sources: map.sources, decoded: decodeVlqMappings(map.mappings) };
}

function classifySecret(name) {
  const n = name.toLowerCase();
  if (n.indexOf("password") >= 0 || n.indexOf("passwd") >= 0 || n.indexOf("pwd") >= 0) return "password";
  if (n.indexOf("private") >= 0) return "private_key";
  if (n.indexOf("token") >= 0) return "token";
  if (n.indexOf("credential") >= 0) return "credential";
  if (n.indexOf("key") >= 0) return "api_key";
  return "secret";
}

function findSecretLeaks(root, allFiles) {
  const leaks = [];
  for (const abs of allFiles) {
    if (!/\.(m?js)$/.test(abs)) continue;
    let content;
    try {
      content = fs.readFileSync(abs, "utf8");
    } catch {
      continue;
    }
    const sm = extractSourceMap(abs, content);
    SECRET_RE.lastIndex = 0;
    let mm;
    while ((mm = SECRET_RE.exec(content)) !== null) {
      const value = mm[2] ?? mm[3] ?? mm[4];
      if (!value) continue;
      // Group 1 is the credential name; locate its absolute start.
      const nameStart = mm.index + mm[0].indexOf(mm[1]);
      const pos = lineColOf(content, nameStart);
      const entry = {
        bundleFile: path.relative(root, abs).split(path.sep).join("/"),
        genLine: pos.line,
        genCol: pos.col,
        origSource: null,
        origLine: null,
        origCol: null,
        kind: classifySecret(mm[1]),
      };
      if (sm) {
        const mapped = mapGenerated(sm.decoded, pos.line, pos.col, sm.sources);
        if (mapped) {
          entry.origSource = mapped.origSource;
          entry.origLine = mapped.origLine;
          entry.origCol = mapped.origCol;
        }
      }
      leaks.push(entry);
    }
  }
  leaks.sort((a, b) =>
    a.bundleFile.localeCompare(b.bundleFile) ||
    a.genLine - b.genLine ||
    a.genCol - b.genCol ||
    a.kind.localeCompare(b.kind));
  return leaks;
}

/* ============================================================
 * audit: main routine
 * ============================================================ */

function auditDist(distDir) {
  const root = path.resolve(distDir);
  const cfg = JSON.parse(fs.readFileSync(path.join(root, "gateway-manifest.json"), "utf8"));
  const plugins = isPlainObject(cfg.plugins) ? cfg.plugins : {};

  const orphans = [];
  const missing_files = new Set();
  const missing_links = new Set();
  const unknown_policies = new Set();
  const sri_issues = [];

  const registered = new Set(["gateway-manifest.json"]);
  let allowedPolicies = null;
  const schemaRel = typeof cfg.policySchema === "string" ? cfg.policySchema : "";
  if (schemaRel) {
    registered.add(schemaRel.split(path.sep).join("/"));
    const schemaAbs = safeJoin(root, schemaRel);
    if (!schemaAbs || !fs.existsSync(schemaAbs) || !fs.statSync(schemaAbs).isFile()) {
      missing_files.add(schemaRel);
    } else {
      try {
        const schema = JSON.parse(fs.readFileSync(schemaAbs, "utf8"));
        if (schema && Array.isArray(schema.allowedPolicies)) {
          allowedPolicies = new Set(schema.allowedPolicies.map(String));
        }
      } catch {
        missing_files.add(schemaRel);
      }
    }
  } else {
    missing_files.add("");
  }

  for (const [id, p0] of Object.entries(plugins)) {
    const p = isPlainObject(p0) ? p0 : {};
    const rel = typeof p.file === "string" ? p.file : "";
    const abs = safeJoin(root, rel);
    let fileOk = false;
    if (abs && fs.existsSync(abs) && fs.statSync(abs).isFile()) {
      registered.add(rel.split(path.sep).join("/"));
      fileOk = true;
    } else {
      missing_files.add(rel);
    }

    const links = Array.isArray(p.links) ? p.links : [];
    for (const l of links) {
      if (typeof l !== "string" || !(l in plugins)) missing_links.add(id + "->" + l);
    }

    if (allowedPolicies && Array.isArray(p.policies)) {
      for (const pol of p.policies) {
        if (typeof pol === "string" && !allowedPolicies.has(pol)) unknown_policies.add(id + ":" + pol);
      }
    }

    if (fileOk) {
      const issue = checkSri(id, p, abs);
      if (issue) sri_issues.push(issue);
    } else {
      const stage = typeof p.stage === "string" ? p.stage : "";
      if (stage === "ingress" || stage === "auth" || stage === "panel") {
        sri_issues.push(typeof p.integrity === "string" && p.integrity.trim() !== "" ? id + ":mismatch" : id + ":missing");
      }
    }
  }

  const allFiles = walkFiles(root);
  for (const abs of allFiles) {
    const rel = path.relative(root, abs).split(path.sep).join("/");
    if (registered.has(rel) || rel.endsWith(".map")) continue;
    if (/\.(m?js|json)$/.test(rel)) orphans.push(rel);
  }
  orphans.sort();

  const cycles = findCycles(plugins);
  const secret_leaks = findSecretLeaks(root, allFiles);

  const missingFiles = [...missing_files].sort();
  const missingLinks = [...missing_links].sort();
  const unknownPolicies = [...unknown_policies].sort();
  sri_issues.sort();

  const ok = orphans.length === 0 && missingFiles.length === 0 && missingLinks.length === 0 &&
    unknownPolicies.length === 0 && sri_issues.length === 0 && cycles.length === 0 &&
    secret_leaks.length === 0;

  return {
    ok,
    orphans,
    missing_files: missingFiles,
    missing_links: missingLinks,
    unknown_policies: unknownPolicies,
    sri_issues,
    cycles,
    secret_leaks,
  };
}

function makeBenchFixtures(dir) {
  fs.mkdirSync(path.join(dir, "plugins"), { recursive: true });
  fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
  const routes = [];
  for (let i = 0; i < 400; i++) {
    routes.push({
      id: `rt-${i}`,
      path: `/api/v1/svc-${i}`,
      rewrite: `/v1/svc-${i}`,
      upstream: `https://svc-${i}.public.test/api`,
      authMode: i % 5 === 0 ? "none" : "oidc",
      rateLimitPerMin: 500,
      corsOrigin: "https://console.public.test",
      stripHeaders: ["X-Forwarded-For", "X-Original-URL", "X-Rewrite-URL"],
      addHeaders: { "X-Request-Source": "gw" },
      errorPageHtml: i % 8 === 0 ? `<p>err ${i}</p><script>x()</script>` : `<p>err ${i}</p>`,
    });
  }
  const plugins = {};
  for (let i = 0; i < 60; i++) {
    const id = i === 0 ? "gw-ingress" : `plg-${i}`;
    const rel = `plugins/${id}.mjs`;
    const body = `export const id = "${id}";\nexport const n = ${i};\n`;
    fs.writeFileSync(path.join(dir, rel), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    plugins[id] = { file: rel, stage: i === 0 ? "ingress" : "panel", integrity: sri, links: i === 0 ? [] : ["gw-ingress"], policies: ["rate-limit"] };
  }
  fs.writeFileSync(path.join(dir, "schemas/policies.json"), JSON.stringify({ allowedPolicies: ["rate-limit", "mtls-check"] }));
  fs.writeFileSync(path.join(dir, "gateway-manifest.json"), JSON.stringify({ entry: "gw-ingress", policySchema: "schemas/policies.json", plugins }));
  return { routes };
}

function runBench() {
  const dir = path.join(process.cwd(), ".bench_gwguard_tmp");
  fs.rmSync(dir, { recursive: true, force: true });
  const cfg = makeBenchFixtures(dir);
  const t0 = performance.now();
  let cRes, aRes;
  for (let r = 0; r < 6; r++) {
    for (let j = 0; j < 140; j++) {
      cRes = cleanConfig(deepClone(cfg));
    }
    aRes = auditDist(dir);
  }
  const dt = (performance.now() - t0) / 1000;
  fs.rmSync(dir, { recursive: true, force: true });
  console.log(JSON.stringify({ ok: true, elapsed_s: Number(dt.toFixed(4)), routes_kept: cRes.routes_kept, audit_ok: aRes.ok }));
}

const [, , cmd, target] = process.argv;
if (cmd === "clean" && target) {
  console.log(JSON.stringify(cleanConfig(JSON.parse(fs.readFileSync(target, "utf8")))));
} else if (cmd === "audit" && target) {
  console.log(JSON.stringify(auditDist(target)));
} else if (cmd === "bench") {
  runBench();
} else {
  console.error("usage: node gwguard.mjs clean <file> | audit <dir> | bench");
  process.exit(2);
}
