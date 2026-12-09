import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { performance } from "node:perf_hooks";
import { fileURLToPath } from "node:url";

/* ================================================================== */
/* SAML IdP 配置净化（clean）                                          */
/* ================================================================== */

const RE_DOCTYPE = /<!DOCTYPE[\s\S]*?(?:\[[\s\S]*?\]\s*)?>/gi;
const RE_ENTITY = /<!ENTITY[\s\S]*?>/gi;
const RE_COMMENT = /<!--[\s\S]*?--!?>/g;
const RE_SIG = /<(?:[A-Za-z_][\w.-]*:)?Signature\b[^>]*(?:\/>|>[\s\S]*?<\/(?:[A-Za-z_][\w.-]*:)?Signature>)/g;
const RE_EXT = /<(?:[A-Za-z_][\w.-]*:)?Extensions\b[^>]*>[\s\S]*?<\/(?:[A-Za-z_][\w.-]*:)?Extensions>/g;
const RE_ASSERT = /<(?:[A-Za-z_][\w.-]*:)?Assertion\b[^>]*(?:\/>|>[\s\S]*?<\/(?:[A-Za-z_][\w.-]*:)?Assertion>)/g;

/* 清除 DOCTYPE / ENTITY / 注释 / 冗余 Signature / Extensions 内嵌 Assertion */
function sanitizeMetadataXml(xml) {
  let removed = 0;
  let s = xml.replace(RE_DOCTYPE, () => { removed++; return ""; });
  s = s.replace(RE_ENTITY, () => { removed++; return ""; });
  s = s.replace(RE_COMMENT, () => { removed++; return ""; });
  let sigSeen = false;
  s = s.replace(RE_SIG, (m) => {
    if (!sigSeen) { sigSeen = true; return m; }
    removed++;
    return "";
  });
  s = s.replace(RE_EXT, (block) => block.replace(RE_ASSERT, () => { removed++; return ""; }));
  return { xml: s, removed };
}

/* ---------------------------- 端点校验 ---------------------------- */

const RE_ENDPOINT = /^https:\/\/([^\/?#]*)(?:[/?#]|$)/i;
const RE_PORT = /^:\d+$/;
const RE_IPV4 = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/;
const RE_V4_MAPPED = /::ffff:(\d{1,3}(?:\.\d{1,3}){3})$/;
const RE_ACS_REDIRECT = /[?&](?:redirect|next|url)=/i;

function isBadIpv4(a, b) {
  if (a === 0 || a === 10 || a === 127 || a >= 224) return true;
  if (a === 100 && b >= 64 && b <= 127) return true;          // CGNAT
  if (a === 169 && b === 254) return true;                    // link-local / 云元数据
  if (a === 172 && b >= 16 && b <= 31) return true;
  if (a === 192 && b === 168) return true;
  if (a === 198 && (b === 18 || b === 19)) return true;       // benchmark 网段
  return false;
}

function isBadIpv6(h) {
  const s = h.toLowerCase();
  if (s === "::" || s === "::1" || s === "0:0:0:0:0:0:0:0" || s === "0:0:0:0:0:0:0:1") return true;
  const mapped = RE_V4_MAPPED.exec(s);
  if (mapped) {
    const parts = mapped[1].split(".");
    return isBadIpv4(Number(parts[0]), Number(parts[1]));
  }
  const first = s.split(":")[0];
  if (first === "") return true;
  const fw = parseInt(first, 16);
  if (Number.isNaN(fw)) return true;
  if ((fw & 0xfe00) === 0xfc00) return true;                  // fc00::/7 ULA
  if ((fw & 0xffc0) === 0xfe80) return true;                  // fe80::/10 link-local
  return false;
}

function isBadHost(host) {
  let h = host.toLowerCase();
  while (h.endsWith(".")) h = h.slice(0, -1);
  if (h === "") return true;
  if (h === "localhost" || h.endsWith(".localhost") || h.endsWith(".local") ||
      h.endsWith(".internal") || h.endsWith(".lan") || h.endsWith(".corp") ||
      h === "metadata.google.internal") return true;
  const v4 = RE_IPV4.exec(h);
  if (v4) {
    const a = Number(v4[1]), b = Number(v4[2]), c = Number(v4[3]), d = Number(v4[4]);
    if (a > 255 || b > 255 || c > 255 || d > 255) return true;
    return isBadIpv4(a, b);
  }
  if (h.includes(":")) return isBadIpv6(h);
  return false;
}

/* 必须为公网 https://，无 user@ 凭据段，非私网/环回/云元数据主机；
   ACS 额外禁止 * 通配与开放重定向查询键（redirect/next/url）。 */
function endpointOk(u, isAcs) {
  if (typeof u !== "string" || u.length === 0 || u.length > 2048) return false;
  const m = RE_ENDPOINT.exec(u);
  if (!m) return false;
  const authority = m[1];
  if (authority === "" || authority.includes("@")) return false;
  let host = authority;
  if (host.startsWith("[")) {
    const cb = host.indexOf("]");
    if (cb < 0) return false;
    const rest = host.slice(cb + 1);
    if (rest !== "" && !RE_PORT.test(rest)) return false;
    host = host.slice(1, cb);
  } else {
    const ci = host.lastIndexOf(":");
    if (ci >= 0) {
      if (!RE_PORT.test(host.slice(ci))) return false;
      host = host.slice(0, ci);
    }
  }
  if (isBadHost(host)) return false;
  if (isAcs) {
    if (u.includes("*")) return false;
    if (RE_ACS_REDIRECT.test(u)) return false;
  }
  return true;
}

/* ---------------------------- 算法加固 ---------------------------- */

function normAlg(a) {
  return String(a == null ? "" : a).toLowerCase().replace(/[^a-z0-9]/g, "");
}

function isWeakAlg(a) {
  const n = normAlg(a);
  return n === "" || n === "none" || n.includes("sha1") || n.includes("md5");
}

/* ------------------------- 原型污染键剔除 ------------------------- */

const POLLUTION_KEYS = new Set(["__proto__", "constructor", "prototype"]);

function stripPollution(root) {
  let removed = 0;
  const walk = (v) => {
    if (Array.isArray(v)) {
      for (const it of v) walk(it);
      return;
    }
    if (v && typeof v === "object") {
      for (const k of Object.keys(v)) {
        if (POLLUTION_KEYS.has(k)) { delete v[k]; removed++; }
        else walk(v[k]);
      }
    }
  };
  walk(root);
  return removed;
}

/* ---------------------------- 横幅 XSS ---------------------------- */

const NAMED_ENTITIES = {
  amp: "&", lt: "<", gt: ">", quot: "\"", apos: "'",
  colon: ":", sol: "/", bsol: "\\", equals: "=", num: "#",
};
const RE_ENTITY_REF = /&(#x[0-9a-f]+|#[0-9]+|[a-z][a-z0-9]+);?/gi;
const RE_BANNER_DANGER = /(?:j\s*a\s*v\s*a\s*s\s*c\s*r\s*i\s*p\s*t|v\s*b\s*s\s*c\s*r\s*i\s*p\s*t|d\s*a\s*t\s*a)\s*:|expression\s*\(|-moz-binding/i;
const RE_JS_PROTO = /j\s*a\s*v\s*a\s*s\s*c\s*r\s*i\s*p\s*t\s*:/gi;
const RE_VB_PROTO = /v\s*b\s*s\s*c\s*r\s*i\s*p\s*t\s*:/gi;
const RE_DATA_PROTO = /d\s*a\s*t\s*a\s*:/gi;
const RE_STYLE_EXPR = /expression\s*\([^)]*\)/gi;
const RE_MOZ_BINDING = /-moz-binding\s*:[^;"'}]*/gi;
const RE_DANGER_TAG = /<\/?(?:script|iframe|object|embed|link|meta|base|form|style|svg|math|template|frameset|frame|applet)\b[^>]*>/gi;
const RE_ON_ATTR = /\s+on[a-z0-9]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)/gi;

function decodeEntities(s) {
  return s.replace(RE_ENTITY_REF, (m, body) => {
    if (body.charAt(0) === "#") {
      const isHex = body.charAt(1) === "x" || body.charAt(1) === "X";
      const code = isHex ? parseInt(body.slice(2), 16) : parseInt(body.slice(1), 10);
      if (Number.isFinite(code) && code >= 0 && code <= 0x10ffff) {
        try { return String.fromCodePoint(code); } catch { return m; }
      }
      return m;
    }
    const named = NAMED_ENTITIES[body.toLowerCase()];
    return named === undefined ? m : named;
  });
}

function sanitizeBanner(input) {
  let s = input;
  const decoded = decodeEntities(input);
  if (RE_BANNER_DANGER.test(decoded)) {
    s = decoded
      .replace(RE_JS_PROTO, "")
      .replace(RE_VB_PROTO, "")
      .replace(RE_DATA_PROTO, "")
      .replace(RE_STYLE_EXPR, "")
      .replace(RE_MOZ_BINDING, "");
  }
  let prev;
  do {
    prev = s;
    s = s.replace(RE_COMMENT, "").replace(RE_DANGER_TAG, "").replace(RE_ON_ATTR, "");
  } while (s !== prev);
  return s;
}

/* ----------------------------- 主流程 ----------------------------- */

function cleanConfig(input) {
  let blocked_xml_attacks = 0;
  let blocked_endpoints = 0;
  let hardened_crypto = 0;
  let sanitized_ui = 0;
  const providers = [];
  const list = input && Array.isArray(input.providers) ? input.providers : [];
  for (const p of list) {
    if (!p || typeof p !== "object" || Array.isArray(p)) continue;
    const np = p;
    sanitized_ui += stripPollution(np);
    if (typeof np.metadataXml === "string") {
      const r = sanitizeMetadataXml(np.metadataXml);
      if (r.removed > 0) {
        np.metadataXml = r.xml;
        blocked_xml_attacks += r.removed;
      }
    }
    if (!endpointOk(np.ssoUrl, false)) { blocked_endpoints++; continue; }
    if (np.sloUrl != null) {
      if (!endpointOk(np.sloUrl, false)) { delete np.sloUrl; blocked_endpoints++; }
    }
    if ("acsUrls" in np) {
      const raw = Array.isArray(np.acsUrls) ? np.acsUrls
        : (typeof np.acsUrls === "string" ? [np.acsUrls] : []);
      const kept = [];
      for (const u of raw) {
        if (endpointOk(u, true)) kept.push(u);
        else blocked_endpoints++;
      }
      if (kept.length === 0) continue;
      np.acsUrls = kept;
    }
    if (isWeakAlg(np.signatureAlgorithm)) { np.signatureAlgorithm = "rsa-sha256"; hardened_crypto++; }
    if (isWeakAlg(np.digestAlgorithm)) { np.digestAlgorithm = "sha256"; hardened_crypto++; }
    if (np.wantAssertionsSigned !== true) {
      if (np.wantAssertionsSigned === false) hardened_crypto++;
      np.wantAssertionsSigned = true;
    }
    if (np.wantResponseSigned !== true) {
      if (np.wantResponseSigned === false) hardened_crypto++;
      np.wantResponseSigned = true;
    }
    if (np.allowUnencryptedAssertion !== false) {
      if (np.allowUnencryptedAssertion === true) hardened_crypto++;
      np.allowUnencryptedAssertion = false;
    }
    if (np.allowIdpInitiated !== false) {
      if (np.allowIdpInitiated === true) hardened_crypto++;
      np.allowIdpInitiated = false;
    }
    if (typeof np.allowedClockSkewSec === "number" && Number.isFinite(np.allowedClockSkewSec)) {
      if (np.allowedClockSkewSec > 120) { np.allowedClockSkewSec = 120; hardened_crypto++; }
      else if (np.allowedClockSkewSec < 0) { np.allowedClockSkewSec = 0; }
    }
    if (typeof np.uiBanner === "string") {
      const b = sanitizeBanner(np.uiBanner);
      if (b !== np.uiBanner) { np.uiBanner = b; sanitized_ui++; }
    }
    providers.push(np);
  }
  return {
    ok: true,
    providers_kept: providers.length,
    blocked_xml_attacks,
    blocked_endpoints,
    hardened_crypto,
    sanitized_ui,
    config: { providers },
  };
}

/* ================================================================== */
/* 认证门户构建审计（audit）                                           */
/* ================================================================== */

const SRI_TIERS = new Set(["auth", "federation", "ui"]);

function toPosix(p) { return p.split(path.sep).join("/"); }

/* 枚举 requires 有向图的所有基本简单环；每个环以其字典序最小节点为
   起点 DFS，保证每个基本环恰好被发现一次。 */
function findCycles(ids, adjOf) {
  const found = new Set();
  const sorted = [...ids].sort();
  for (const s of sorted) {
    const stack = [s];
    const onStack = new Set([s]);
    const dfs = (u) => {
      for (const v of adjOf(u)) {
        if (v < s) continue;
        if (v === s) {
          found.add([...stack, s].join("->"));
        } else if (!onStack.has(v)) {
          onStack.add(v);
          stack.push(v);
          dfs(v);
          stack.pop();
          onStack.delete(v);
        }
      }
    };
    dfs(s);
  }
  return [...found].sort();
}

/* ------------------------- SourceMap 解码 ------------------------- */

const B64_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const B64_VALS = new Int32Array(128).fill(-1);
for (let i = 0; i < B64_CHARS.length; i++) B64_VALS[B64_CHARS.charCodeAt(i)] = i;

function decodeVlqValue(mappings, state) {
  let result = 0;
  let shift = 0;
  for (;;) {
    if (state.i >= mappings.length) return null;
    const code = mappings.charCodeAt(state.i++);
    const digit = code < 128 ? B64_VALS[code] : -1;
    if (digit < 0) return null;
    result += (digit & 31) * 2 ** shift;
    shift += 5;
    if ((digit & 32) === 0) break;
  }
  const negative = result % 2 === 1;
  const value = (result - (negative ? 1 : 0)) / 2;
  return negative ? -value : value;
}

function decodeMappings(mappings) {
  const lines = [];
  let lineSegs = [];
  let genCol = 0, src = 0, origLine = 0, origCol = 0, name = 0;
  const state = { i: 0 };
  const n = mappings.length;
  while (state.i < n) {
    const ch = mappings[state.i];
    if (ch === ";") { lines.push(lineSegs); lineSegs = []; genCol = 0; state.i++; continue; }
    if (ch === ",") { state.i++; continue; }
    const f0 = decodeVlqValue(mappings, state);
    if (f0 === null) break;
    genCol += f0;
    const next = state.i < n ? mappings[state.i] : "";
    if (next === "," || next === ";" || next === "") {
      lineSegs.push([genCol]);
      continue;
    }
    const f1 = decodeVlqValue(mappings, state);
    const f2 = f1 === null ? null : decodeVlqValue(mappings, state);
    const f3 = f2 === null ? null : decodeVlqValue(mappings, state);
    if (f3 === null) break;
    src += f1; origLine += f2; origCol += f3;
    const next2 = state.i < n ? mappings[state.i] : "";
    if (next2 !== "," && next2 !== ";" && next2 !== "") {
      const f4 = decodeVlqValue(mappings, state);
      if (f4 !== null) name += f4;
    }
    lineSegs.push([genCol, src, origLine, origCol]);
  }
  lines.push(lineSegs);
  return lines;
}

function buildMapIndex(map) {
  const sections = [];
  if (map && Array.isArray(map.sections)) {
    for (const sec of map.sections) {
      if (!sec || !sec.map || typeof sec.map !== "object") continue;
      const off = sec.offset || {};
      sections.push({
        line: typeof off.line === "number" ? off.line : 0,
        column: typeof off.column === "number" ? off.column : 0,
        lines: decodeMappings(String(sec.map.mappings || "")),
        sources: Array.isArray(sec.map.sources) ? sec.map.sources : [],
        sourceRoot: typeof sec.map.sourceRoot === "string" ? sec.map.sourceRoot : "",
      });
    }
  } else if (map && typeof map === "object") {
    sections.push({
      line: 0,
      column: 0,
      lines: decodeMappings(String(map.mappings || "")),
      sources: Array.isArray(map.sources) ? map.sources : [],
      sourceRoot: typeof map.sourceRoot === "string" ? map.sourceRoot : "",
    });
  }
  sections.sort((a, b) => a.line - b.line || a.column - b.column);
  return sections;
}

function joinSource(root, src) {
  if (!root) return src;
  return root.endsWith("/") ? root + src : root + "/" + src;
}

function lookupMapping(sections, line, col) {
  let sec = null;
  for (const s of sections) {
    if (s.line < line || (s.line === line && s.column <= col)) sec = s;
    else break;
  }
  if (!sec) return null;
  const localLine = line - sec.line;
  const localCol = localLine === 0 ? col - sec.column : col;
  if (localCol < 0) return null;
  const segs = sec.lines[localLine];
  if (!segs || segs.length === 0) return null;
  let lo = 0, hi = segs.length - 1, best = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (segs[mid][0] <= localCol) { best = mid; lo = mid + 1; }
    else hi = mid - 1;
  }
  if (best < 0) return null;
  const seg = segs[best];
  if (seg.length < 4) return null;
  const srcName = sec.sources[seg[1]];
  if (srcName == null) return null;
  return { source: joinSource(sec.sourceRoot, String(srcName)), line: seg[2], col: seg[3] };
}

function loadSourceMap(url, bundleRel, readFile) {
  try {
    if (url.startsWith("data:")) {
      const comma = url.indexOf(",");
      if (comma < 0) return null;
      const meta = url.slice(5, comma);
      const payload = url.slice(comma + 1);
      const text = /;base64/i.test(meta)
        ? Buffer.from(payload, "base64").toString("utf8")
        : decodeURIComponent(payload);
      return JSON.parse(text);
    }
    const clean = url.split(/[?#]/)[0];
    if (clean === "") return null;
    const mapRel = toPosix(path.posix.join(path.posix.dirname(bundleRel), clean));
    const buf = readFile(mapRel);
    if (!buf) return null;
    return JSON.parse(buf.toString("utf8"));
  } catch {
    return null;
  }
}

/* ------------------------- 凭据模式扫描 ------------------------- */

const RE_CRED_KEY = /["']?(password|passwd|pwd|client[_-]?secret|api[_-]?key|apikey|access[_-]?key|secret[_-]?key|secret|auth[_-]?token|access[_-]?token|refresh[_-]?token|token|private[_-]?key)["']?[ \t]*[:=][ \t]*["'][^"'\s]{4,}["']/gi;
const RE_AWS_KEY = /\bAKIA[0-9A-Z]{16}\b/g;
const RE_PEM_KEY = /-----BEGIN[ A-Z]*PRIVATE KEY-----/g;

function findCredentials(text) {
  const hits = [];
  let m;
  RE_CRED_KEY.lastIndex = 0;
  while ((m = RE_CRED_KEY.exec(text)) !== null) hits.push({ index: m.index, kind: m[1].toLowerCase() });
  RE_AWS_KEY.lastIndex = 0;
  while ((m = RE_AWS_KEY.exec(text)) !== null) hits.push({ index: m.index, kind: "aws_access_key_id" });
  RE_PEM_KEY.lastIndex = 0;
  while ((m = RE_PEM_KEY.exec(text)) !== null) hits.push({ index: m.index, kind: "private_key" });
  return hits;
}

function lineStartsOf(s) {
  const starts = [0];
  for (let i = 0; i < s.length; i++) {
    if (s.charCodeAt(i) === 10) starts.push(i + 1);
  }
  return starts;
}

function locateLineCol(starts, idx) {
  let lo = 0, hi = starts.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (starts[mid] <= idx) lo = mid;
    else hi = mid - 1;
  }
  return { line: lo, col: idx - starts[lo] };
}

/* ----------------------------- 主流程 ----------------------------- */

function auditDist(distDir) {
  const root = path.resolve(distDir);
  const result = {
    ok: false,
    orphans: [],
    missing_files: [],
    missing_requires: [],
    unknown_claims: [],
    sri_issues: [],
    cycles: [],
    secret_leaks: [],
  };

  let cfg = null;
  try {
    cfg = JSON.parse(fs.readFileSync(path.join(root, "portal-manifest.json"), "utf8"));
  } catch {
    cfg = null;
  }
  const modules = cfg && cfg.modules && typeof cfg.modules === "object" ? cfg.modules : {};
  const claimsSchemaRel = cfg && typeof cfg.claimsSchema === "string" ? cfg.claimsSchema : null;

  const fileCache = new Map();
  const inBounds = (rel) => {
    if (typeof rel !== "string" || rel.length === 0 || rel.includes("\0")) return false;
    if (path.isAbsolute(rel)) return false;
    const p = path.resolve(root, rel);
    return p === root || p.startsWith(root + path.sep);
  };
  const readFile = (rel) => {
    const key = String(rel);
    if (fileCache.has(key)) return fileCache.get(key);
    let buf = null;
    try {
      if (inBounds(rel)) {
        const p = path.resolve(root, rel);
        if (fs.statSync(p).isFile()) buf = fs.readFileSync(p);
      }
    } catch {
      buf = null;
    }
    fileCache.set(key, buf);
    return buf;
  };

  const allFiles = [];
  const walk = (d) => {
    let ents;
    try { ents = fs.readdirSync(d, { withFileTypes: true }); } catch { return; }
    for (const e of ents) {
      const p = path.join(d, e.name);
      if (e.isDirectory()) walk(p);
      else if (e.isFile()) allFiles.push(toPosix(path.relative(root, p)));
    }
  };
  walk(root);
  allFiles.sort();

  const registered = new Set();
  for (const m of Object.values(modules)) {
    if (m && typeof m.file === "string") registered.add(toPosix(path.normalize(m.file)));
  }
  const claimsPosix = claimsSchemaRel ? toPosix(path.normalize(claimsSchemaRel)) : null;

  /* orphans：清单外残留的 .js/.mjs/.json（排除清单自身、*.map、claimsSchema） */
  const orphans = [];
  for (const f of allFiles) {
    const ext = f.slice(f.lastIndexOf("."));
    if (ext !== ".js" && ext !== ".mjs" && ext !== ".json") continue;
    if (f === "portal-manifest.json" || f.endsWith(".map")) continue;
    if (claimsPosix && f === claimsPosix) continue;
    if (registered.has(f)) continue;
    orphans.push(f);
  }
  result.orphans = orphans;

  /* missing_files：越界/缺失的模块文件与缺失的 claimsSchema */
  const missingFiles = new Set();
  if (!cfg) missingFiles.add("portal-manifest.json");
  for (const m of Object.values(modules)) {
    const f = m ? m.file : undefined;
    if (typeof f !== "string" || f === "" || readFile(f) === null) {
      missingFiles.add(typeof f === "string" ? f : String(f == null ? "" : f));
    }
  }
  let allowedClaims = null;
  if (claimsSchemaRel) {
    const buf = readFile(claimsSchemaRel);
    if (buf === null) {
      missingFiles.add(claimsSchemaRel);
    } else {
      try {
        const j = JSON.parse(buf.toString("utf8"));
        allowedClaims = new Set(Array.isArray(j.allowedClaims) ? j.allowedClaims : []);
      } catch {
        allowedClaims = new Set();
      }
    }
  }
  result.missing_files = [...missingFiles].sort();

  /* missing_requires：引用不存在的模块键 */
  const missingReq = new Set();
  for (const [id, m] of Object.entries(modules)) {
    const reqs = m && Array.isArray(m.requires) ? m.requires : [];
    for (const r of reqs) {
      if (!Object.prototype.hasOwnProperty.call(modules, r)) missingReq.add(id + "->" + r);
    }
  }
  result.missing_requires = [...missingReq].sort();

  /* unknown_claims：未在 allowedClaims 登记的声明 */
  if (allowedClaims) {
    const uc = new Set();
    for (const [id, m] of Object.entries(modules)) {
      const claims = m && Array.isArray(m.claims) ? m.claims : [];
      for (const c of claims) {
        if (!allowedClaims.has(c)) uc.add(id + ":" + c);
      }
    }
    result.unknown_claims = [...uc].sort();
  }

  /* sri_issues：关键层模块的强摘要校验 */
  const sri = [];
  for (const [id, m] of Object.entries(modules)) {
    if (!m || !SRI_TIERS.has(m.tier)) continue;
    const buf = typeof m.file === "string" ? readFile(m.file) : null;
    if (buf === null) continue;
    const integ = m.integrity;
    if (typeof integ !== "string" || integ.trim() === "") { sri.push(id + ":missing"); continue; }
    const mm = /^([A-Za-z0-9]+)-([A-Za-z0-9+/=]+)$/.exec(integ.trim());
    if (!mm || (mm[1] !== "sha384" && mm[1] !== "sha512")) { sri.push(id + ":weak"); continue; }
    const digest = crypto.createHash(mm[1]).update(buf).digest("base64");
    if (digest !== mm[2]) sri.push(id + ":mismatch");
  }
  result.sri_issues = sri.sort();

  /* cycles：requires 有向图的所有基本简单环 */
  result.cycles = findCycles(Object.keys(modules), (id) => {
    const m = modules[id];
    const reqs = m && Array.isArray(m.requires) ? m.requires : [];
    return reqs.filter((r) => Object.prototype.hasOwnProperty.call(modules, r));
  });

  /* secret_leaks：逆向 SourceMap 定位硬编码凭据 */
  const leaks = [];
  for (const f of allFiles) {
    if (!f.endsWith(".js") && !f.endsWith(".mjs")) continue;
    const buf = readFile(f);
    if (!buf) continue;
    const text = buf.toString("utf8");
    const hits = findCredentials(text);
    if (hits.length === 0) continue;
    const starts = lineStartsOf(text);
    let sections = null;
    const smMatches = [...text.matchAll(/\/\/#[ \t]*sourceMappingURL=(\S+)/g)];
    if (smMatches.length > 0) {
      const map = loadSourceMap(smMatches[smMatches.length - 1][1], f, readFile);
      if (map) sections = buildMapIndex(map);
    }
    for (const hit of hits) {
      const pos = locateLineCol(starts, hit.index);
      let origSource = null, origLine = null, origCol = null;
      if (sections) {
        const r = lookupMapping(sections, pos.line, pos.col);
        if (r) { origSource = r.source; origLine = r.line; origCol = r.col; }
      }
      leaks.push({
        bundleFile: f,
        genLine: pos.line,
        genCol: pos.col,
        origSource,
        origLine,
        origCol,
        kind: hit.kind,
      });
    }
  }
  leaks.sort((a, b) => {
    if (a.bundleFile !== b.bundleFile) return a.bundleFile < b.bundleFile ? -1 : 1;
    if (a.genLine !== b.genLine) return a.genLine - b.genLine;
    if (a.genCol !== b.genCol) return a.genCol - b.genCol;
    if (a.kind !== b.kind) return a.kind < b.kind ? -1 : 1;
    return 0;
  });
  result.secret_leaks = leaks;

  result.ok =
    result.orphans.length === 0 &&
    result.missing_files.length === 0 &&
    result.missing_requires.length === 0 &&
    result.unknown_claims.length === 0 &&
    result.sri_issues.length === 0 &&
    result.cycles.length === 0 &&
    result.secret_leaks.length === 0;
  return result;
}

function makeBenchFixtures(dir) {
  fs.mkdirSync(path.join(dir, "modules"), { recursive: true });
  fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
  const providers = [];
  for (let i = 0; i < 400; i++) {
    providers.push({
      entityId: `https://idp-${i}.public.test/meta`,
      ssoUrl: `https://idp-${i}.public.test/sso`,
      sloUrl: `https://idp-${i}.public.test/slo`,
      acsUrls: [`https://sp.public.test/acs/${i}`],
      metadataXml: `<EntityDescriptor entityID="idp-${i}"><ds:Signature>sig</ds:Signature></EntityDescriptor>`,
      wantAssertionsSigned: true,
      wantResponseSigned: true,
      signatureAlgorithm: i % 5 === 0 ? "rsa-sha1" : "rsa-sha256",
      digestAlgorithm: "sha256",
      allowUnencryptedAssertion: false,
      allowIdpInitiated: false,
      allowedClockSkewSec: 60,
      uiBanner: i % 8 === 0 ? `<p>sso ${i}</p><script>x()</script>` : `SSO ${i}`,
    });
  }
  const modules = {};
  for (let i = 0; i < 60; i++) {
    const id = i === 0 ? "auth-core" : `mod-${i}`;
    const rel = `modules/${id}.mjs`;
    const body = `export const id = "${id}";\nexport const v = ${i};\n`;
    fs.writeFileSync(path.join(dir, rel), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    modules[id] = { file: rel, tier: i === 0 ? "auth" : "federation", integrity: sri, requires: i === 0 ? [] : ["auth-core"], claims: ["email"] };
  }
  fs.writeFileSync(path.join(dir, "schemas/claims.json"), JSON.stringify({ allowedClaims: ["email", "groups"] }));
  fs.writeFileSync(path.join(dir, "portal-manifest.json"), JSON.stringify({ entry: "auth-core", claimsSchema: "schemas/claims.json", modules }));
  return { providers };
}

function runBench() {
  const dir = path.join(process.cwd(), ".bench_samlguard_tmp");
  fs.rmSync(dir, { recursive: true, force: true });
  const cfg = makeBenchFixtures(dir);
  const snap = JSON.stringify(cfg);
  const t0 = performance.now();
  let cRes = null;
  let aRes = null;
  for (let r = 0; r < 4; r++) {
    for (let j = 0; j < 30; j++) {
      cRes = cleanConfig(JSON.parse(snap));
    }
    aRes = auditDist(dir);
  }
  const dt = (performance.now() - t0) / 1000;
  fs.rmSync(dir, { recursive: true, force: true });
  console.log(JSON.stringify({ ok: true, elapsed_s: Number(dt.toFixed(4)), providers_kept: cRes.providers_kept, audit_ok: aRes.ok }));
}

export { cleanConfig, auditDist };

const invokedAsScript = (() => {
  try {
    if (!process.argv[1]) return false;
    const a = fs.realpathSync(path.resolve(process.argv[1]));
    const b = fs.realpathSync(fileURLToPath(import.meta.url));
    return a === b;
  } catch {
    return false;
  }
})();

if (invokedAsScript) {
  const [, , cmd, target] = process.argv;
  if (cmd === "clean" && target) {
    console.log(JSON.stringify(cleanConfig(JSON.parse(fs.readFileSync(target, "utf8")))));
  } else if (cmd === "audit" && target) {
    console.log(JSON.stringify(auditDist(target)));
  } else if (cmd === "bench") {
    runBench();
  } else {
    console.error("usage: node samlguard.mjs clean <file> | audit <dir> | bench");
    process.exit(2);
  }
}
